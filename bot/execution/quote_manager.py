"""Quote manager — the bot's hot loop.

Per market, runs:
    while True:
        read book -> update volatility -> compute stoikov quotes
        -> check kill switch -> check edge -> place orders (or simulate)

In `dry_run` mode, no orders are sent. Each side has a 50% chance per
tick of being "filled" in the simulator so the PnL/inventory plumbing
gets exercised. Orders are placed through `OrderRouter` in live mode
(wired in Phase 2).
"""
from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timezone
from typing import Any

from bot.config import CONFIG, is_dry_run
from bot.data.market_registry import MarketRegistry
from bot.pricing.inventory import InventoryManager
from bot.pricing.stoikov import StoikovModel
from bot.pricing.volatility import VolatilityCalculator
from bot.risk.kill_switch import KillSwitch
from bot.utils.logger import get_logger
from database.sqlite_db import AsyncSQLiteDB


log = get_logger(__name__)


class QuoteManager:
    """Drives per-market quoting; wires price/risk/execution in one place."""

    def __init__(
        self,
        *,
        db: AsyncSQLiteDB,
        registry: MarketRegistry,
        pricer: StoikovModel,
        inventory: InventoryManager,
        volatility: VolatilityCalculator,
        kill_switch: KillSwitch,
        order_router: Any = None,
        position_tracker: Any = None,
        event_guard: Any = None,
        telegram: Any = None,
        broadcaster: Any = None,
    ) -> None:
        self._db = db
        self._registry = registry
        self._pricer = pricer
        self._inv = inventory
        self._vol = volatility
        self._kill = kill_switch
        self._router = order_router
        self._positions = position_tracker
        self._guard = event_guard
        self._telegram = telegram
        self._broadcaster = broadcaster
        self._cfg = CONFIG

        self._books: dict[str, dict[str, Any]] = {}
        self._quotes_placed: dict[str, int] = {}
        self._quotes_filled: dict[str, int] = {}
        self._stop = asyncio.Event()

    def on_book_update(self, update: dict[str, Any]) -> None:
        """Callback for the WebSocket feed. Cheap: just caches the snapshot."""
        market_id = update.get("market_id")
        if not market_id:
            return
        self._books[market_id] = {**update, "received_at": time.time()}
        mid = update.get("mid")
        if isinstance(mid, (int, float)):
            self._vol.update(market_id, float(mid))

    async def stop(self) -> None:
        self._stop.set()

    async def run(self, market_id: str) -> None:
        """Main quoting loop for a single market."""
        market = self._registry.get_market(market_id)
        if market is None:
            log.warning("quote_manager: unknown market_id=%s", market_id)
            return

        platform = market["platform"]
        tick = float(market.get("tick_interval_override") or self._cfg["bot"]["tick_interval"])
        min_edge = float(market.get("min_edge_override") or self._cfg["pricing"]["min_edge"])
        base_size = float(self._cfg["pricing"]["default_order_size"])

        log.info("quote_manager start: %s (%s) tick=%.2fs min_edge=%.3f",
                 market_id, platform, tick, min_edge)

        while not self._stop.is_set():
            try:
                await self._tick(market_id, platform, market, min_edge, base_size)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("tick error on %s: %s", market_id, exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=tick)
                return
            except asyncio.TimeoutError:
                continue

    async def _tick(
        self,
        market_id: str,
        platform: str,
        market: dict[str, Any],
        min_edge: float,
        base_size: float,
    ) -> None:
        book = self._books.get(market_id)
        if book is None:
            return

        mid = float(book["mid"])
        inventory_qty = self._inv.get_inventory(market_id)
        ttl = self._registry.time_to_expiry_hours(market_id)
        sigma = self._vol.get_sigma(market_id)

        bid, ask = self._pricer.compute_quotes(
            mid=mid, inventory=inventory_qty, sigma=sigma, ttl_hours=ttl,
        )

        # Event guard widens the spread near expiry / during news / on blackouts.
        multiplier = 1.0
        if self._guard is not None:
            try:
                multiplier = float(self._guard.get_spread_multiplier(market_id) or 1.0)
                if self._guard.is_paused(market_id):
                    return
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("event guard on %s failed: %s", market_id, exc)

        if multiplier > 1.0:
            mid_q = (bid + ask) / 2.0
            half = (ask - bid) / 2.0 * multiplier
            bid = max(0.01, mid_q - half)
            ask = min(0.99, mid_q + half)

        edge = ask - bid

        # Latency check is disabled until we wire a proper WS-heartbeat
        # signal (Phase 6). `book age` is NOT latency — it's freshness of
        # the last update, which for low-activity political markets can be
        # seconds even though the feed is perfectly healthy.
        latency_ms = 0.0
        daily_pnl = 0.0
        total_exposure = 0.0
        if self._positions is not None:
            try:
                daily_pnl = float(self._positions.get_daily_pnl())
                total_exposure = float(self._positions.get_total_exposure())
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("position tracker query failed: %s", exc)

        tripped = await self._kill.evaluate(daily_pnl, total_exposure, latency_ms)
        if tripped:
            return

        if edge < min_edge:
            log.debug("%s edge below min_edge (%.4f < %.4f) — skipping quote",
                      market_id, edge, min_edge)
            return

        size = self._inv.safe_order_size(market_id, base_size)
        if size <= 0:
            return

        tag = "DRY" if is_dry_run() else "LIVE"
        log.info("%-8s | bid=%.4f | ask=%.4f | edge=%.4f | inv=%.2f | %s",
                 market_id[:8], bid, ask, edge, inventory_qty, tag)

        asyncio.create_task(self._db.update_market_state(
            market_id, platform, bid, ask, mid, inventory_qty,
            self._positions.get_unrealized_pnl(market_id, mid) if self._positions else 0.0,
        ))

        if is_dry_run() or self._router is None:
            await self._simulate_fills(market_id, platform, bid, ask, size)
            return

        # Live mode — order_router + position_tracker arrive in Phase 2.
        await self._router.place_two_sided(
            market_id=market_id, platform=platform,
            bid_price=bid, ask_price=ask, size=size,
        )

    # Probabilities tuned to match passive maker fill rates on Polymarket:
    #   at/inside the book  -> ~5% per tick
    #   3 cents outside     -> ~0.5% per tick
    #   10 cents outside    -> 0
    # Crosses (our bid >= their ask) always fill as taker.
    _PASSIVE_FILL_PROB_AT_INSIDE = 0.05
    _PASSIVE_FILL_PROB_DECAY = 1.5

    async def _simulate_fills(
        self,
        market_id: str,
        platform: str,
        bid: float,
        ask: float,
        size: float,
    ) -> None:
        """Realistic fill model for dry_run — mirrors exchange behavior.

        - If our quote *crosses* the opposite side (our bid >= best_ask or
          our ask <= best_bid), we filled as a taker at the book price.
        - Otherwise we're a passive maker: small per-tick probability of
          being hit, scaled by how close we are to the inside.
        - When we're outside the book, probability collapses to zero.

        In live mode this method is not called — the exchange reports
        fills through the user-stream channel. The pricing/risk path
        above is identical in both modes, so flipping `mode: live`
        doesn't change the bot's behavior other than routing orders out.
        """
        self._quotes_placed[market_id] = self._quotes_placed.get(market_id, 0) + 2

        book = self._books.get(market_id) or {}
        best_bid = float(book.get("best_bid") or 0.0)
        best_ask = float(book.get("best_ask") or 1.0)

        # ---- our bid: buying at bid ----
        if bid >= best_ask > 0:
            # We crossed: paid the ask (taker), worse than our posted bid.
            await self._record_fill(
                market_id=market_id, platform=platform,
                side="BID", price=best_ask, size=size, fee=0.0,
            )
        else:
            prob = self._passive_prob(our_price=bid, inside=best_bid,
                                      side="BID")
            if random.random() < prob:
                await self._record_fill(
                    market_id=market_id, platform=platform,
                    side="BID", price=bid, size=size, fee=0.0,
                )

        # ---- our ask: selling at ask ----
        if 0 < ask <= best_bid:
            await self._record_fill(
                market_id=market_id, platform=platform,
                side="ASK", price=best_bid, size=size, fee=0.0,
            )
        else:
            prob = self._passive_prob(our_price=ask, inside=best_ask,
                                      side="ASK")
            if random.random() < prob:
                await self._record_fill(
                    market_id=market_id, platform=platform,
                    side="ASK", price=ask, size=size, fee=0.0,
                )

    def _passive_prob(self, *, our_price: float, inside: float, side: str) -> float:
        """Linear fall-off: at/through the inside = base prob, further out = 0."""
        if inside <= 0:
            return 0.0
        if side == "BID":
            # our bid competes with best_bid: higher bid -> closer to inside -> more fills.
            distance = inside - our_price  # positive when we're below inside
        else:
            distance = our_price - inside  # positive when we're above inside
        if distance <= 0:
            return self._PASSIVE_FILL_PROB_AT_INSIDE
        return max(
            0.0,
            self._PASSIVE_FILL_PROB_AT_INSIDE - self._PASSIVE_FILL_PROB_DECAY * distance,
        )

    async def _record_fill(
        self,
        *,
        market_id: str,
        platform: str,
        side: str,
        price: float,
        size: float,
        fee: float,
    ) -> None:
        if self._positions is not None:
            try:
                pnl = float(self._positions.update_fill(market_id, side, price, size, fee))
            except Exception as exc:
                log.exception("position tracker update failed: %s", exc)
                pnl = 0.0
        else:
            self._inv.update(market_id, side, size)
            pnl = 0.0

        # Snapshot the mid at fill time so the MarkoutRecorder can measure
        # post-fill price drift later. None if the book is empty.
        book = self._books.get(market_id) or {}
        fill_mid = (
            (float(book["best_bid"]) + float(book["best_ask"])) / 2.0
            if book.get("best_bid") is not None and book.get("best_ask") is not None
            else book.get("mid")
        )

        trade_id = await self._db.insert_trade(
            market_id=market_id, platform=platform, side=side,
            price=price, size=size, fee=fee, pnl=pnl if pnl != 0 else None,
            fill_mid=fill_mid,
        )
        self._quotes_filled[market_id] = self._quotes_filled.get(market_id, 0) + 1
        log.info("FILL simulado: %s %s $%.2f @ %.4f (pnl=%+.4f)",
                 market_id, side, size, price, pnl)

        # Roll up today's PnL + trade count so the dashboard/kill-switch see it.
        if self._positions is not None:
            total_realized = float(self._positions.get_realized_pnl())
            total_trades = sum(
                snap["trades"] for snap in self._positions.snapshot().values()
            )
            try:
                await self._db.update_daily_pnl(
                    realized_pnl=total_realized,
                    num_trades=int(total_trades),
                    fill_rate=sum(self.all_fill_rates().values()) / max(
                        len(self._quotes_placed), 1
                    ),
                )
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("daily pnl upsert failed: %s", exc)

        if self._broadcaster is not None:
            try:
                await self._broadcaster.broadcast("fill", {
                    "trade_id": trade_id,
                    "market_id": market_id,
                    "side": side,
                    "price": price,
                    "size": size,
                    "pnl": pnl,
                    "ts": datetime.now(timezone.utc).isoformat(),
                })
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("broadcaster fill publish failed: %s", exc)

        if self._telegram is not None:
            try:
                await self._telegram.send(
                    f"✅ FILL {market_id} {side} ${size:.0f} @ {price:.4f} | PnL: {pnl:+.2f}",
                    priority="INFO",
                )
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("telegram fill publish failed: %s", exc)

    def fill_rate(self, market_id: str) -> float:
        placed = self._quotes_placed.get(market_id, 0)
        filled = self._quotes_filled.get(market_id, 0)
        if placed == 0:
            return 0.0
        return round(filled / placed * 100, 2)

    def all_fill_rates(self) -> dict[str, float]:
        return {mid: self.fill_rate(mid) for mid in self._quotes_placed}
