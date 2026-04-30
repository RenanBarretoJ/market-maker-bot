"""Quote manager — the bot's hot loop.

Per market, runs:
    while True:
        read book -> update volatility -> compute stoikov quotes
        -> check kill switch -> EV gate -> place orders (always via router)

The pipeline is **identical between dry_run and live**: every quote goes
through ``OrderRouter.place_two_sided`` and gets a journaled intent. In
dry_run we additionally simulate fills against those journaled intents
using the existing fill model, but the bookkeeping path (PnL, trades,
intent state, router cache) is the same one the reconciler uses for
real broker fills — so dry_run exercises the live execution surface.
"""
from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timezone
from typing import Any

from bot.config import CONFIG, is_dry_run, is_live_mode
from bot.data.market_registry import MarketRegistry
from bot.execution.clordid import make_nonce
from bot.execution.fill_bookkeeper import FillBookkeeper
from bot.execution.intent import OrderIntentMeta
from bot.execution.order_router import OpenOrder
from bot.pricing.inventory import InventoryManager
from bot.pricing.stoikov import StoikovModel
from bot.pricing.volatility import VolatilityCalculator
from bot.risk.ev_gate import EvGate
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
        ev_gate: EvGate | None = None,
        order_router: Any = None,
        position_tracker: Any = None,
        event_guard: Any = None,
        telegram: Any = None,
        broadcaster: Any = None,
        model_prob_provider: Any = None,
        fill_bookkeeper: FillBookkeeper | None = None,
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

        # EV gate: by default, REQUIRE model_prob whenever we're in live.
        # In dry_run, we still let orders through (the gate just records
        # that there is no calibrated model), so the simulation pipeline
        # keeps exercising every code path.
        if ev_gate is None:
            ev_gate = EvGate(
                min_edge_bps=0.0,
                fee_bps_per_side=float(
                    CONFIG.get("execution", {}).get("fee_bps_per_side", 50.0)
                ),
                require_model_prob=is_live_mode(),
            )
        self._ev_gate = ev_gate
        # model_prob_provider is a callable (market_id) -> float | None.
        # When None (default), no calibrated model exists yet — gate will
        # block live orders. This is the desired safe default.
        self._model_prob_provider = model_prob_provider

        # FillBookkeeper centralises the (position, trade, intent, router-cache)
        # quartet. Built lazily if not injected so legacy tests still work.
        if fill_bookkeeper is None and position_tracker is not None:
            fill_bookkeeper = FillBookkeeper(
                db=db, position_tracker=position_tracker, router=order_router,
            )
        self._bookkeeper = fill_bookkeeper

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

        # ── EV gate ────────────────────────────────────────────────────────
        # market_implied_prob = mid (book-derived). model_prob comes from
        # a calibrated provider; None means "no calibrated model yet" and
        # the gate will block live orders by default.
        market_implied_prob = float(mid)
        model_prob: float | None = None
        if self._model_prob_provider is not None:
            try:
                mp = self._model_prob_provider(market_id)
                model_prob = float(mp) if mp is not None else None
            except Exception as exc:
                log.exception("model_prob_provider failed on %s: %s", market_id, exc)
                model_prob = None

        bid_dec = self._ev_gate.evaluate(
            side="BID", our_price=bid,
            market_implied_prob=market_implied_prob,
            model_prob=model_prob,
        )
        ask_dec = self._ev_gate.evaluate(
            side="ASK", our_price=ask,
            market_implied_prob=market_implied_prob,
            model_prob=model_prob,
        )

        if not (bid_dec.allow or ask_dec.allow):
            log.info(
                "%s EV gate block: bid=%s ask=%s",
                market_id[:8], bid_dec.reason, ask_dec.reason,
            )
            return

        size = self._inv.safe_order_size(market_id, base_size)
        if size <= 0:
            return

        tag = "DRY" if is_dry_run() else "LIVE"
        log.info(
            "%-8s | bid=%.4f | ask=%.4f | edge=%.4f | inv=%.2f | "
            "model_p=%s mid=%.4f | %s",
            market_id[:8], bid, ask, edge, inventory_qty,
            ("None" if model_prob is None else f"{model_prob:.4f}"),
            mid, tag,
        )

        asyncio.create_task(self._db.update_market_state(
            market_id, platform, bid, ask, mid, inventory_qty,
            self._positions.get_unrealized_pnl(market_id, mid) if self._positions else 0.0,
        ))

        # The ``net_edge_bps`` of whichever side was allowed is the most
        # honest summary; if both were allowed, we average. Cost is the same
        # on both sides for now.
        allowed_edges = [
            d.net_edge_bps for d in (bid_dec, ask_dec)
            if d.allow and d.net_edge_bps is not None
        ]
        avg_net_edge_bps = (
            sum(allowed_edges) / len(allowed_edges) if allowed_edges else 0.0
        )
        intent_meta = OrderIntentMeta(
            nonce=make_nonce(),
            model_prob=model_prob,
            market_implied_prob=market_implied_prob,
            expected_edge_bps=float(avg_net_edge_bps),
            cost_bps=float(bid_dec.cost_bps),
        )

        # Always route through OrderRouter — that's the only path that
        # journals the intent. In dry_run, the router runs in dry mode
        # itself and does not call any broker; we then simulate fills
        # against the journaled intents below.
        if self._router is None:
            return
        orders = await self._router.place_two_sided(
            market_id=market_id, platform=platform,
            bid_price=bid, ask_price=ask, size=size,
            intent_meta=intent_meta,
        )
        if is_dry_run():
            await self._simulate_fills_for_orders(orders, market_id, platform)

    # Probabilities tuned to match passive maker fill rates on Polymarket:
    #   at/inside the book  -> ~5% per tick
    #   3 cents outside     -> ~0.5% per tick
    #   10 cents outside    -> 0
    # Crosses (our bid >= their ask) always fill as taker.
    _PASSIVE_FILL_PROB_AT_INSIDE = 0.05
    _PASSIVE_FILL_PROB_DECAY = 1.5

    async def _simulate_fills_for_orders(
        self,
        orders: list[OpenOrder],
        market_id: str,
        platform: str,
    ) -> None:
        """Decide which journaled orders fill this tick, route to FillBookkeeper.

        Orders must already exist in ``order_intents`` (state='submitted').
        For each filled side, we transition the intent to 'filled' via the
        bookkeeper — same path the reconciler uses for real broker fills.
        """
        if not orders:
            return
        self._quotes_placed[market_id] = self._quotes_placed.get(market_id, 0) + len(orders)

        book = self._books.get(market_id) or {}
        best_bid = float(book.get("best_bid") or 0.0)
        best_ask = float(book.get("best_ask") or 1.0)

        for order in orders:
            fill_price = self._decide_sim_fill_price(
                side=order.side, our_price=order.price,
                best_bid=best_bid, best_ask=best_ask,
            )
            if fill_price is None:
                continue
            await self._book_simulated_fill(
                order=order, platform=platform, fill_price=fill_price,
            )

    def _decide_sim_fill_price(
        self, *, side: str, our_price: float, best_bid: float, best_ask: float,
    ) -> float | None:
        """Returns the fill price if this side fills this tick, else None."""
        if side == "BID":
            # Crossed: pay the ask (taker fill).
            if our_price >= best_ask > 0:
                return best_ask
            prob = self._passive_prob(our_price=our_price, inside=best_bid, side="BID")
        else:
            if 0 < our_price <= best_bid:
                return best_bid
            prob = self._passive_prob(our_price=our_price, inside=best_ask, side="ASK")
        if random.random() < prob:
            return our_price
        return None

    async def _book_simulated_fill(
        self, *, order: OpenOrder, platform: str, fill_price: float,
    ) -> None:
        """Run a sim fill through the same bookkeeper the reconciler uses."""
        if self._bookkeeper is None:
            log.warning(
                "quote_manager: no bookkeeper wired — sim fill cid=%s dropped",
                order.client_order_id,
            )
            return

        # Snapshot the mid at fill time for markout.
        book = self._books.get(order.market_id) or {}
        fill_mid = (
            (float(book["best_bid"]) + float(book["best_ask"])) / 2.0
            if book.get("best_bid") is not None and book.get("best_ask") is not None
            else book.get("mid")
        )

        try:
            was_new, pnl = await self._bookkeeper.record_fill(
                client_order_id=order.client_order_id,
                market_id=order.market_id,
                platform=platform,
                side=order.side,
                fill_price=float(fill_price),
                fill_size=float(order.size),
                fee=0.0,
                fill_mid=fill_mid,
                broker_order_id=order.order_id,
            )
        except Exception as exc:
            log.exception("sim fill bookkeeping failed cid=%s: %s",
                          order.client_order_id, exc)
            return

        if not was_new:
            # Already booked (e.g. same clordid hit twice in the same tick).
            return

        self._quotes_filled[order.market_id] = (
            self._quotes_filled.get(order.market_id, 0) + 1
        )
        log.info(
            "FILL simulado: %s %s $%.2f @ %.4f cid=%s pnl=%+.4f",
            order.market_id, order.side, order.size, fill_price,
            order.client_order_id, pnl,
        )

        # Roll up today's PnL + trade count for dashboard/kill-switch.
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
            except Exception as exc:
                log.exception("daily pnl upsert failed: %s", exc)

        if self._broadcaster is not None:
            try:
                await self._broadcaster.broadcast("fill", {
                    "client_order_id": order.client_order_id,
                    "market_id": order.market_id,
                    "side": order.side,
                    "price": float(fill_price),
                    "size": float(order.size),
                    "pnl": pnl,
                    "ts": datetime.now(timezone.utc).isoformat(),
                })
            except Exception as exc:
                log.exception("broadcaster fill publish failed: %s", exc)

        if self._telegram is not None:
            try:
                await self._telegram.send(
                    f"✅ FILL {order.market_id} {order.side} ${order.size:.0f} "
                    f"@ {fill_price:.4f} | PnL: {pnl:+.2f}",
                    priority="INFO",
                )
            except Exception as exc:
                log.exception("telegram fill publish failed: %s", exc)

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

    def fill_rate(self, market_id: str) -> float:
        placed = self._quotes_placed.get(market_id, 0)
        filled = self._quotes_filled.get(market_id, 0)
        if placed == 0:
            return 0.0
        return round(filled / placed * 100, 2)

    def all_fill_rates(self) -> dict[str, float]:
        return {mid: self.fill_rate(mid) for mid in self._quotes_placed}
