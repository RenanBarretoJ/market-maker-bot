"""Multi-platform order router.

Abstracts Polymarket (py-clob-client) and Kalshi (REST over httpx) behind
a single `place_two_sided`/`cancel` interface.

Every order is JOURNALED into ``order_intents`` BEFORE the broker is
contacted. The journal is keyed by ``client_order_id`` (clordid) which is
deterministic per (market, side, price, size, nonce). This gives:

  * **Idempotency** — a retry inside the same tick reuses the same
    clordid, so the broker dedups and we don't double-spend.
  * **Reconciliation surface** — a network failure leaves the row in
    state ``unknown`` rather than disappearing; a separate reconciler
    can later ask the broker "did this clordid land?".

In ``dry_run`` (or when credentials are missing) every call still gets
journaled with mode='dry_run' so logs/dashboards see the same shape as
live, but no network call is made.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from bot.config import CONFIG, ENV, is_dry_run, mode
from bot.execution.clordid import make_clordid
from bot.execution.intent import OrderIntentMeta
from bot.execution.tick_size import DEFAULT_TICK, round_to_tick
from bot.utils.logger import get_logger


log = get_logger(__name__)


@dataclass
class OpenOrder:
    order_id: str            # broker_id when live; clordid when dry
    client_order_id: str
    market_id: str
    platform: str
    side: str                # "BID" | "ASK"
    price: float
    size: float
    placed_at: float = field(default_factory=time.time)

    def age_seconds(self) -> float:
        return time.time() - self.placed_at


class OrderRouter:
    """Single entry point for order lifecycle. Safe in dry-run by default."""

    def __init__(self, db: Any = None, registry: Any = None) -> None:
        """``db`` is the AsyncSQLiteDB used for journaling intents.

        It is optional only so that legacy tests/instantiations that don't
        care about persistence can construct the router without a DB.
        Production code MUST pass a real DB instance — without it, the
        idempotency journal is silently disabled.

        ``registry`` is the MarketRegistry; used to look up per-market
        tick size for price rounding before journaling. When None, every
        market falls back to the default 0.01 tick.
        """
        self._cfg = CONFIG
        self._db = db
        self._registry = registry
        self._stale_minutes = float(CONFIG["execution"]["stale_order_minutes"])
        self._deviation_pct = float(CONFIG["execution"]["price_deviation_pct"])
        self._max_open = int(CONFIG["execution"]["max_open_orders"])
        self._open: dict[str, list[OpenOrder]] = {}
        self._lock = asyncio.Lock()

    def _tick_for(self, market_id: str) -> float:
        if self._registry is None:
            return DEFAULT_TICK
        try:
            return float(self._registry.get_tick_size(market_id))
        except Exception:
            return DEFAULT_TICK

    # ── inspection ──────────────────────────────────────────────────────────

    def open_count(self) -> int:
        return sum(len(v) for v in self._open.values())

    def discard_open(self, market_id: str, client_order_id: str) -> None:
        """Remove a specific order from the in-memory open list.

        Called when an order reaches a terminal state (filled, rejected,
        externally-cancelled) and we don't want it considered for stale /
        drift checks anymore. The persistent state is updated separately
        in `order_intents`; this method only touches the runtime cache.
        """
        existing = self._open.get(market_id, [])
        self._open[market_id] = [
            o for o in existing if o.client_order_id != client_order_id
        ]

    def get_open_orders(self) -> dict[str, list[dict[str, Any]]]:
        return {
            mid: [
                {
                    "order_id": o.order_id,
                    "client_order_id": o.client_order_id,
                    "side": o.side,
                    "price": o.price,
                    "size": o.size,
                    "age_s": o.age_seconds(),
                }
                for o in orders
            ]
            for mid, orders in self._open.items()
        }

    # ── placement ───────────────────────────────────────────────────────────

    async def place_two_sided(
        self,
        *,
        market_id: str,
        platform: str,
        bid_price: float,
        ask_price: float,
        size: float,
        intent_meta: OrderIntentMeta | None = None,
    ) -> list[OpenOrder]:
        """Place a bid + ask pair, cancelling drifted or stale orders first.

        ``intent_meta`` is the audit envelope from the signal layer. It is
        accepted as Optional only for backwards-compat with legacy callers
        (e.g. a kill-switch tests harness); production callers MUST pass it.
        """
        async with self._lock:
            if self.open_count() >= self._max_open:
                log.warning("order_router: max_open_orders (%d) hit — skipping",
                            self._max_open)
                return []

            # Snap to the market's tick grid up-front so the drift check,
            # the journaled price, and the deterministic clordid all see
            # the same value. Without this, two ticks that round to the
            # same grid would show as drift and trigger a cancel/replace.
            tick = self._tick_for(market_id)
            bid_price = round_to_tick(float(bid_price), tick)
            ask_price = round_to_tick(float(ask_price), tick)

            await self._cancel_if_drifted(market_id, bid_price, ask_price)
            await self._cancel_stale(market_id)

            orders: list[OpenOrder] = []
            for side, price in (("BID", bid_price), ("ASK", ask_price)):
                order = await self._submit_one(
                    market_id=market_id, platform=platform,
                    side=side, price=price, size=size,
                    intent_meta=intent_meta,
                )
                if order is not None:
                    orders.append(order)
            return orders

    async def _submit_one(
        self,
        *,
        market_id: str,
        platform: str,
        side: str,
        price: float,
        size: float,
        intent_meta: OrderIntentMeta | None,
    ) -> OpenOrder | None:
        # Price is already tick-rounded by ``place_two_sided`` upstream.
        nonce = (intent_meta.nonce if intent_meta else f"{int(time.time()*1000)}")
        cid = make_clordid(
            market_id=market_id, side=side,
            price=price, size=size, nonce=nonce,
        )

        # ── 1. Journal intent BEFORE submission ─────────────────────────────
        fresh = True
        if self._db is not None:
            fresh = await self._db.insert_order_intent(
                client_order_id=cid,
                market_id=market_id, platform=platform,
                side=side, price=price, size=size,
                mode=mode(),
                model_prob=intent_meta.model_prob if intent_meta else None,
                market_implied_prob=(
                    intent_meta.market_implied_prob if intent_meta else None
                ),
                expected_edge_bps=(
                    intent_meta.expected_edge_bps if intent_meta else None
                ),
                cost_bps=intent_meta.cost_bps if intent_meta else None,
            )
            if not fresh:
                # Same intent already journaled — must NOT submit again.
                log.warning(
                    "order_router: clordid=%s already journaled — skipping retry",
                    cid,
                )
                return None

        # ── 2. dry_run path ────────────────────────────────────────────────
        if is_dry_run() or not self._has_credentials(platform):
            if self._db is not None:
                await self._db.update_order_intent_state(
                    cid, state="submitted", broker_order_id=cid,
                )
            log.info(
                "[DRY] %s %s %s $%.2f @ %.4f cid=%s",
                market_id[:12], platform, side, size, price, cid,
            )
            order = OpenOrder(
                order_id=cid, client_order_id=cid,
                market_id=market_id, platform=platform,
                side=side, price=float(price), size=float(size),
            )
            self._open.setdefault(market_id, []).append(order)
            return order

        # ── 3. live path ───────────────────────────────────────────────────
        try:
            broker_id = await self._submit_live(
                cid, platform, market_id, side, price, size,
            )
            if self._db is not None:
                await self._db.update_order_intent_state(
                    cid, state="submitted", broker_order_id=broker_id,
                )
            order = OpenOrder(
                order_id=broker_id, client_order_id=cid,
                market_id=market_id, platform=platform,
                side=side, price=float(price), size=float(size),
            )
            self._open.setdefault(market_id, []).append(order)
            log.info("[LIVE] submitted cid=%s broker=%s", cid, broker_id)
            return order
        except Exception as exc:
            # Critical: do NOT mark as 'rejected' here. We may have lost only
            # the response; the broker may still have accepted. State stays
            # 'unknown' until the reconciler resolves it.
            if self._db is not None:
                await self._db.update_order_intent_state(
                    cid, state="unknown", error=repr(exc)[:512],
                )
            log.exception(
                "order_router submit failed cid=%s: %s — left in 'unknown' for reconciliation",
                cid, exc,
            )
            return None

    # ── cancellation ────────────────────────────────────────────────────────

    async def cancel_market(self, market_id: str) -> int:
        """Cancel every open order for a market.

        Returns the count actually confirmed by the broker. Orders whose
        cancel ack was lost stay in ``_open`` (intent state='unknown')
        so the reconciler can resolve them.
        """
        async with self._lock:
            orders = list(self._open.get(market_id, []))
            kept: list[OpenOrder] = []
            count = 0
            for o in orders:
                if await self._submit_cancel(o):
                    count += 1
                else:
                    kept.append(o)
            self._open[market_id] = kept
            return count

    async def cancel_all_orders(self) -> int:
        async with self._lock:
            count = 0
            markets = list(self._open.keys())
            for mid in markets:
                orders = list(self._open.get(mid, []))
                kept: list[OpenOrder] = []
                for o in orders:
                    if await self._submit_cancel(o):
                        count += 1
                    else:
                        kept.append(o)
                self._open[mid] = kept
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
                if not await self._submit_cancel(o):
                    # Cancel ack lost — order may still be live at broker.
                    # Keep it in _open; reconciler chases the 'unknown' intent.
                    keep.append(o)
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
                if not await self._submit_cancel(o):
                    fresh.append(o)
            else:
                fresh.append(o)
        self._open[market_id] = fresh

    async def _submit_cancel(self, order: OpenOrder) -> bool:
        """Cancel one order. Returns True iff confirmed by the broker.

        Dry-run path: always confirms (intent goes to 'cancelled').

        Live path: marks intent ``cancel_pending`` BEFORE the broker call.
        On success → 'cancelled' (terminal). On failure → 'unknown' with
        the error message; the order is NOT removed from the router cache
        by this function — the caller must keep it in ``_open`` so the
        reconciler can resolve the broker-side state of truth.
        """
        if is_dry_run() or order.client_order_id == order.order_id:
            if self._db is not None:
                try:
                    await self._db.update_order_intent_state(
                        order.client_order_id, state="cancelled",
                    )
                except Exception as exc:  # pragma: no cover — defensive
                    log.exception(
                        "cancel: dry intent transition failed cid=%s: %s",
                        order.client_order_id, exc,
                    )
            log.info("[DRY] cancel %s %s cid=%s", order.market_id,
                     order.side, order.client_order_id)
            return True

        # Live: arm the transient state so the reconciler can disambiguate
        # "we asked for cancel but never heard back".
        if self._db is not None:
            try:
                await self._db.update_order_intent_state(
                    order.client_order_id, state="cancel_pending",
                )
            except Exception as exc:  # pragma: no cover — defensive
                log.exception(
                    "cancel: cancel_pending transition failed cid=%s: %s",
                    order.client_order_id, exc,
                )

        try:
            await self._submit_live_cancel(order)
        except Exception as exc:
            # Cancel ack lost — order may still be alive at the broker.
            # Mark 'unknown' (not 'cancelled') so the reconciler queries
            # broker truth before the order disappears from our view.
            if self._db is not None:
                try:
                    await self._db.update_order_intent_state(
                        order.client_order_id,
                        state="unknown",
                        error=f"cancel_failed: {exc!r}"[:512],
                    )
                except Exception:  # pragma: no cover — defensive
                    log.exception(
                        "cancel: unknown transition failed cid=%s",
                        order.client_order_id,
                    )
            log.exception(
                "order_router cancel failed cid=%s: %s — left in 'unknown' "
                "for reconciliation",
                order.client_order_id, exc,
            )
            return False

        if self._db is not None:
            try:
                await self._db.update_order_intent_state(
                    order.client_order_id, state="cancelled",
                )
            except Exception as exc:  # pragma: no cover — defensive
                log.exception(
                    "cancel: confirmation transition failed cid=%s: %s",
                    order.client_order_id, exc,
                )
        return True

    # ── live stubs (Phase 4 wires them in) ─────────────────────────────────

    async def _submit_live(
        self, cid: str, platform: str, market_id: str,
        side: str, price: float, size: float,
    ) -> str:
        # Live submission is intentionally a stub — wiring the real
        # py-clob-client / Kalshi REST call sits behind a deliberate
        # `mode: live` triple-lock and explicit credentials.
        raise NotImplementedError(
            "live submission not wired yet — keep mode: dry_run until Phase 4"
        )

    async def _submit_live_cancel(self, order: OpenOrder) -> None:
        raise NotImplementedError("live cancel not wired yet")

    def _has_credentials(self, platform: str) -> bool:
        if platform == "polymarket":
            return all(ENV.get(k) for k in (
                "POLYMARKET_API_KEY",
                "POLYMARKET_API_SECRET",
                "POLYMARKET_API_PASSPHRASE",
                "POLYGON_PRIVATE_KEY",
            ))
        if platform == "kalshi":
            v3 = bool(ENV.get("KALSHI_API_KEY_ID") and ENV.get("KALSHI_PRIVATE_KEY_PATH"))
            v2 = bool(ENV.get("KALSHI_API_KEY") and ENV.get("KALSHI_API_SECRET"))
            return v3 or v2
        return False
