"""Fill bookkeeper.

Single, idempotent path for "we just observed a fill on clordid X".
Both the dry-run simulator and the live reconciler call into this — they
must NOT duplicate the bookkeeping logic, otherwise we end up booking
the same fill twice or with subtly different ordering.

Idempotency key: ``trades.client_order_id``. If a row with this clordid
already exists, the call is a no-op and returns ``(False, 0.0)``.

Order of effects (deliberate):

  1. ``position_tracker.update_fill`` — local PnL ledger.
  2. ``db.insert_trade`` — durable record carrying the clordid back-link.
  3. ``db.update_order_intent_state`` — intent transitions to 'filled' or 'partial'.
  4. ``router.discard_open`` — runtime cache cleanup.

Step 2 is the failure-tolerance pivot: if anything below it crashes, we
still have a trade row that the reconciler / dashboard can see.
"""
from __future__ import annotations

from typing import Any

from bot.utils.logger import get_logger


log = get_logger(__name__)


class FillBookkeeper:
    def __init__(
        self,
        *,
        db: Any,
        position_tracker: Any,
        router: Any = None,
    ) -> None:
        self._db = db
        self._positions = position_tracker
        self._router = router

    async def record_fill(
        self,
        *,
        client_order_id: str,
        market_id: str,
        platform: str,
        side: str,
        fill_price: float,
        fill_size: float,
        fee: float = 0.0,
        fill_mid: float | None = None,
        intent_state: str = "filled",
        broker_order_id: str | None = None,
    ) -> tuple[bool, float]:
        """Record a fill exactly once.

        Returns ``(was_new, pnl)``:
          * ``was_new=True`` — first time we see this clordid; PnL booked.
          * ``was_new=False`` — already booked (idempotent no-op); ``pnl=0``.

        Always updates ``order_intents.state`` and removes the order from
        the router's in-memory open list — these are safe to repeat.
        """
        # ── Idempotency ────────────────────────────────────────────────────
        existing = await self._db.get_trade_by_clordid(client_order_id)
        if existing is None:
            try:
                pnl = float(self._positions.update_fill(
                    market_id, side,
                    float(fill_price), float(fill_size), float(fee),
                ))
            except Exception as exc:
                log.exception(
                    "FillBookkeeper: position update failed cid=%s: %s",
                    client_order_id, exc,
                )
                raise

            try:
                await self._db.insert_trade(
                    market_id=market_id,
                    platform=platform,
                    side=side,
                    price=float(fill_price),
                    size=float(fill_size),
                    fee=float(fee),
                    pnl=pnl if pnl != 0 else None,
                    fill_mid=float(fill_mid) if fill_mid is not None else None,
                    client_order_id=client_order_id,
                )
            except Exception as exc:
                # The position update already happened — flagging this loud
                # so reconciliation can clean up. We do NOT silently swallow.
                log.exception(
                    "FillBookkeeper: insert_trade failed cid=%s — POSITION DRIFT POSSIBLE: %s",
                    client_order_id, exc,
                )
                raise
            new = True
        else:
            pnl = 0.0
            new = False

        # ── Always-safe transitions (idempotent) ───────────────────────────
        try:
            await self._db.update_order_intent_state(
                client_order_id,
                state=intent_state,
                broker_order_id=broker_order_id,
            )
        except Exception as exc:  # pragma: no cover — defensive
            log.exception(
                "FillBookkeeper: update_order_intent_state failed cid=%s: %s",
                client_order_id, exc,
            )

        if self._router is not None:
            try:
                self._router.discard_open(market_id, client_order_id)
            except Exception as exc:  # pragma: no cover — defensive
                log.exception(
                    "FillBookkeeper: router.discard_open failed cid=%s: %s",
                    client_order_id, exc,
                )

        return new, pnl
