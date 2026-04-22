"""Multi-platform order router.

Abstracts Polymarket (py-clob-client) and Kalshi (REST over httpx) behind
a single `place_two_sided`/`cancel` interface. In `dry_run` mode or
without API keys, every call is logged and nothing is submitted — this
is the safety net that keeps accidental live trades impossible.

The router also tracks "open" orders in-memory per market so the quote
manager can decide when to re-quote (on price drift > deviation threshold)
and when to cancel stale orders (> `stale_order_minutes`).
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from bot.config import CONFIG, ENV, is_dry_run
from bot.utils.logger import get_logger


log = get_logger(__name__)


@dataclass
class OpenOrder:
    order_id: str
    market_id: str
    platform: str
    side: str            # "BID" | "ASK"
    price: float
    size: float
    placed_at: float = field(default_factory=time.time)

    def age_seconds(self) -> float:
        return time.time() - self.placed_at


class OrderRouter:
    """Single entry point for order lifecycle. Safe in dry-run by default."""

    def __init__(self) -> None:
        self._cfg = CONFIG
        self._stale_minutes = float(CONFIG["execution"]["stale_order_minutes"])
        self._deviation_pct = float(CONFIG["execution"]["price_deviation_pct"])
        self._max_open = int(CONFIG["execution"]["max_open_orders"])
        self._open: dict[str, list[OpenOrder]] = {}
        self._lock = asyncio.Lock()

    def open_count(self) -> int:
        return sum(len(v) for v in self._open.values())

    def get_open_orders(self) -> dict[str, list[dict[str, Any]]]:
        return {
            mid: [
                {
                    "order_id": o.order_id, "side": o.side,
                    "price": o.price, "size": o.size,
                    "age_s": o.age_seconds(),
                }
                for o in orders
            ]
            for mid, orders in self._open.items()
        }

    async def place_two_sided(
        self,
        *,
        market_id: str,
        platform: str,
        bid_price: float,
        ask_price: float,
        size: float,
    ) -> list[OpenOrder]:
        """Place a bid + ask pair, cancelling drifted or stale orders first."""
        async with self._lock:
            if self.open_count() >= self._max_open:
                log.warning("order_router: max_open_orders (%d) hit — skipping",
                            self._max_open)
                return []

            await self._cancel_if_drifted(market_id, bid_price, ask_price)
            await self._cancel_stale(market_id)

            orders: list[OpenOrder] = []
            bid = await self._submit(market_id, platform, "BID", bid_price, size)
            ask = await self._submit(market_id, platform, "ASK", ask_price, size)
            if bid is not None:
                orders.append(bid)
            if ask is not None:
                orders.append(ask)
            return orders

    async def cancel_market(self, market_id: str) -> int:
        async with self._lock:
            orders = self._open.pop(market_id, [])
            count = 0
            for o in orders:
                if await self._submit_cancel(o):
                    count += 1
            return count

    async def cancel_all_orders(self) -> int:
        async with self._lock:
            count = 0
            markets = list(self._open.keys())
            for mid in markets:
                orders = self._open.pop(mid, [])
                for o in orders:
                    if await self._submit_cancel(o):
                        count += 1
            log.warning("order_router: cancelled %d open orders", count)
            return count

    async def _cancel_if_drifted(
        self, market_id: str, bid: float, ask: float,
    ) -> None:
        existing = self._open.get(market_id, [])
        keep: list[OpenOrder] = []
        for o in existing:
            target = bid if o.side == "BID" else ask
            if target <= 0:
                keep.append(o)
                continue
            drift = abs(o.price - target) / target
            if drift > self._deviation_pct:
                log.info("order_router: cancelling drifted %s %s (%.4f->%.4f, %.2f%%)",
                         market_id, o.side, o.price, target, drift * 100)
                await self._submit_cancel(o)
            else:
                keep.append(o)
        self._open[market_id] = keep

    async def _cancel_stale(self, market_id: str) -> None:
        existing = self._open.get(market_id, [])
        fresh: list[OpenOrder] = []
        for o in existing:
            if o.age_seconds() > self._stale_minutes * 60:
                log.info("order_router: cancelling stale %s %s (age=%.0fs)",
                         market_id, o.side, o.age_seconds())
                await self._submit_cancel(o)
            else:
                fresh.append(o)
        self._open[market_id] = fresh

    async def _submit(
        self,
        market_id: str,
        platform: str,
        side: str,
        price: float,
        size: float,
    ) -> OpenOrder | None:
        if is_dry_run() or not self._has_credentials(platform):
            order_id = f"dry-{uuid.uuid4().hex[:10]}"
            log.info("[DRY] order_router submit %s %s %s $%.2f @ %.4f",
                     market_id, platform, side, size, price)
            order = OpenOrder(order_id=order_id, market_id=market_id,
                              platform=platform, side=side,
                              price=price, size=size)
            self._open.setdefault(market_id, []).append(order)
            return order

        try:
            # Live submission path is platform-specific. Kept thin intentionally —
            # Phase 4 wires the Kalshi REST client in; Polymarket uses py-clob-client.
            order_id = await self._submit_live(platform, market_id, side, price, size)
            order = OpenOrder(order_id=order_id, market_id=market_id,
                              platform=platform, side=side,
                              price=price, size=size)
            self._open.setdefault(market_id, []).append(order)
            log.info("[LIVE] order_router submitted %s %s %s $%.2f @ %.4f -> %s",
                     market_id, platform, side, size, price, order_id)
            return order
        except Exception as exc:
            log.exception("order_router submit failed on %s: %s", market_id, exc)
            return None

    async def _submit_live(
        self, platform: str, market_id: str, side: str, price: float, size: float,
    ) -> str:
        # Live submission is intentionally a stub — wiring the real
        # py-clob-client call sits behind a deliberate `mode: live` flip
        # and explicit credentials. Returning a fake id here in live mode
        # without creds is still a dry-run safety net.
        raise NotImplementedError(
            "live submission not wired yet - keep mode: dry_run until Phase 4"
        )

    async def _submit_cancel(self, order: OpenOrder) -> bool:
        if is_dry_run() or order.order_id.startswith("dry-"):
            log.info("[DRY] order_router cancel %s %s %s", order.market_id,
                     order.side, order.order_id)
            return True
        try:
            await self._submit_live_cancel(order)
            return True
        except Exception as exc:
            log.exception("order_router cancel failed for %s: %s", order.order_id, exc)
            return False

    async def _submit_live_cancel(self, order: OpenOrder) -> None:
        raise NotImplementedError("live cancel not wired yet")

    def _has_credentials(self, platform: str) -> bool:
        if platform == "polymarket":
            # CLOB submission needs the 3-leg API auth plus the Polygon
            # wallet key (to sign on-chain orders). Any missing leg => no creds.
            return all(ENV.get(k) for k in (
                "POLYMARKET_API_KEY",
                "POLYMARKET_API_SECRET",
                "POLYMARKET_API_PASSPHRASE",
                "POLYGON_PRIVATE_KEY",
            ))
        if platform == "kalshi":
            # v3: (api_key_id, private_key_path) preferred; v2 accepted as fallback.
            v3 = bool(ENV.get("KALSHI_API_KEY_ID") and ENV.get("KALSHI_PRIVATE_KEY_PATH"))
            v2 = bool(ENV.get("KALSHI_API_KEY") and ENV.get("KALSHI_API_SECRET"))
            return v3 or v2
        return False
