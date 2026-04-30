"""Reconciler.

Periodic background job that closes the loop between what we *think* we
sent and what the broker actually saw. Solves two ailments:

1. **Open intents in `unknown` state** — created when the live submission
   raised an exception (network drop, gateway timeout). The intent rows
   are real; we just don't know what the broker did with them. Each tick,
   we ask the broker for the truth and resolve to filled/rejected/cancelled.

2. **Position drift** — local `position_tracker` view vs broker's view of
   our inventory. Any divergence beyond ``position_tol`` trips the
   kill_switch — we cannot keep quoting on a wrong picture.

Idempotency is enforced by ``trades.client_order_id``: when we resolve a
``filled`` intent we only insert a trade row if there isn't one already
for that clordid. Two reconciler ticks back-to-back will not double-book.

The reconciler is safe with a ``NullBrokerAdapter`` (default) — it just
no-ops. Real Polymarket / Kalshi adapters land in Phase 4.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from bot.execution.broker_adapter import BrokerAdapter, OrderStatus
from bot.execution.fill_bookkeeper import FillBookkeeper
from bot.utils.logger import get_logger


log = get_logger(__name__)


@dataclass
class ReconcileReport:
    intents_checked: int = 0
    resolved_filled: int = 0
    resolved_rejected: int = 0
    resolved_cancelled: int = 0
    still_unknown: int = 0
    position_divergences: int = 0
    errors: int = 0
    details: list[dict[str, Any]] = field(default_factory=list)


class Reconciler:
    def __init__(
        self,
        *,
        db: Any,
        broker: BrokerAdapter,
        position_tracker: Any,
        kill_switch: Any = None,
        telegram: Any = None,
        interval_seconds: float = 60.0,
        unknown_min_age_seconds: float = 30.0,
        position_tol: float = 0.5,
        fill_bookkeeper: FillBookkeeper | None = None,
        order_router: Any = None,
    ) -> None:
        self._db = db
        self._broker = broker
        self._positions = position_tracker
        self._kill = kill_switch
        self._telegram = telegram
        self.interval_seconds = float(interval_seconds)
        self.unknown_min_age_seconds = float(unknown_min_age_seconds)
        self.position_tol = float(position_tol)
        # Same bookkeeper as the QuoteManager. If callers don't pass one,
        # build a private instance (still wired to db + position_tracker;
        # router only used for `discard_open` cleanup, optional).
        self._bookkeeper = fill_bookkeeper or FillBookkeeper(
            db=db, position_tracker=position_tracker, router=order_router,
        )
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    # ── lifecycle ───────────────────────────────────────────────────────────

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="reconciler")
        log.info(
            "reconciler started (interval=%.1fs, position_tol=%.2f)",
            self.interval_seconds, self.position_tol,
        )

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.tick()
            except Exception as exc:
                log.exception("reconciler tick failed: %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.interval_seconds,
                )
                return
            except asyncio.TimeoutError:
                continue

    # ── one tick ────────────────────────────────────────────────────────────

    async def tick(self) -> ReconcileReport:
        report = ReconcileReport()
        await self._resolve_open_intents(report)
        await self._check_positions(report)
        if (
            report.resolved_filled
            or report.resolved_rejected
            or report.resolved_cancelled
            or report.position_divergences
        ):
            log.warning(
                "reconciler: filled=%d rejected=%d cancelled=%d unknown=%d divergences=%d",
                report.resolved_filled, report.resolved_rejected,
                report.resolved_cancelled, report.still_unknown,
                report.position_divergences,
            )
        return report

    # ── intent resolution ──────────────────────────────────────────────────

    async def _resolve_open_intents(self, report: ReconcileReport) -> None:
        try:
            intents = await self._db.get_open_intents()
        except Exception as exc:
            log.exception("reconciler: get_open_intents failed: %s", exc)
            report.errors += 1
            return

        for intent in intents:
            state = intent.get("state")
            # Only chase intents the broker might know about. 'pending' has
            # not been submitted yet (still inside the router lock).
            # 'cancel_pending' = we asked for cancel but lost the ack.
            if state not in ("unknown", "submitted", "partial", "cancel_pending"):
                continue
            if not self._is_old_enough(intent):
                continue
            report.intents_checked += 1
            try:
                status = await self._broker.get_order_status(
                    client_order_id=intent["client_order_id"],
                    broker_order_id=intent.get("broker_order_id"),
                    platform=intent["platform"],
                )
            except Exception as exc:
                log.exception(
                    "reconciler: broker.get_order_status failed for cid=%s: %s",
                    intent["client_order_id"], exc,
                )
                report.errors += 1
                continue
            await self._apply_status(intent, status, report)

    def _is_old_enough(self, intent: dict[str, Any]) -> bool:
        # We only chase intents that have had time to settle. Avoids racing
        # with a freshly-submitted order whose ack just hasn't arrived yet.
        if self.unknown_min_age_seconds <= 0:
            return True
        try:
            created = intent.get("created_at")
            if not created:
                return True
            from datetime import datetime
            ts = datetime.fromisoformat(str(created).replace(" ", "T"))
            age = (datetime.utcnow() - ts).total_seconds()
            return age >= self.unknown_min_age_seconds
        except Exception:
            return True   # if we can't parse, don't block reconciliation

    async def _apply_status(
        self, intent: dict[str, Any], status: OrderStatus, report: ReconcileReport,
    ) -> None:
        cid = intent["client_order_id"]
        if status.state == "filled" or status.state == "partial":
            await self._book_filled(intent, status, report)
            return
        if status.state == "rejected":
            await self._db.update_order_intent_state(
                cid, state="rejected", error=status.error,
            )
            report.resolved_rejected += 1
            report.details.append(
                {"cid": cid, "to": "rejected", "error": status.error}
            )
            return
        if status.state == "cancelled":
            await self._db.update_order_intent_state(cid, state="cancelled")
            report.resolved_cancelled += 1
            report.details.append({"cid": cid, "to": "cancelled"})
            return
        # 'open' or 'unknown' — leave the row as-is for next tick.
        report.still_unknown += 1

    async def _book_filled(
        self, intent: dict[str, Any], status: OrderStatus, report: ReconcileReport,
    ) -> None:
        cid = intent["client_order_id"]
        if status.filled_size <= 0 or status.avg_fill_price <= 0:
            log.warning(
                "reconciler: broker says filled but size/price is 0 (cid=%s) — skipping",
                cid,
            )
            report.still_unknown += 1
            return

        new_state = "partial" if status.state == "partial" else "filled"
        try:
            was_new, pnl = await self._bookkeeper.record_fill(
                client_order_id=cid,
                market_id=intent["market_id"],
                platform=intent["platform"],
                side=intent["side"],
                fill_price=float(status.avg_fill_price),
                fill_size=float(status.filled_size),
                fee=float(status.fee),
                intent_state=new_state,
                broker_order_id=status.broker_order_id,
            )
        except Exception as exc:
            log.exception(
                "reconciler: bookkeeper.record_fill failed cid=%s: %s", cid, exc,
            )
            report.errors += 1
            return

        if was_new:
            log.info(
                "reconciler: booked fill cid=%s %s %s %.4f @ %.4f pnl=%+0.4f",
                cid, intent["market_id"], intent["side"],
                status.filled_size, status.avg_fill_price, pnl,
            )
        report.resolved_filled += 1
        report.details.append({
            "cid": cid, "to": new_state,
            "size": status.filled_size, "price": status.avg_fill_price,
            "was_new": was_new,
        })

    # ── position divergence ────────────────────────────────────────────────

    async def _check_positions(self, report: ReconcileReport) -> None:
        # Walk each platform represented in our local snapshot.
        local = self._positions.all_inventories()
        if not local:
            return

        # For now we ask the broker per-platform. Future optimization: cache
        # by platform from the intents table. Today there's at most 2.
        platforms = await self._platforms_in_use()
        broker_view: dict[str, float] = {}
        for plat in platforms:
            try:
                view = await self._broker.get_positions(plat)
                broker_view.update(view)
            except Exception as exc:
                log.exception(
                    "reconciler: broker.get_positions(%s) failed: %s", plat, exc,
                )
                report.errors += 1

        # If the broker returned nothing (NullBrokerAdapter or missing creds),
        # we cannot judge divergence — skip silently.
        if not broker_view:
            return

        for market_id, local_qty in local.items():
            broker_qty = float(broker_view.get(market_id, 0.0))
            diff = abs(float(local_qty) - broker_qty)
            if diff > self.position_tol:
                report.position_divergences += 1
                report.details.append({
                    "market_id": market_id,
                    "local": float(local_qty),
                    "broker": broker_qty,
                    "diff": diff,
                })
                log.critical(
                    "reconciler: POSITION DIVERGENCE on %s: local=%.4f broker=%.4f diff=%.4f",
                    market_id, local_qty, broker_qty, diff,
                )
                if self._kill is not None:
                    try:
                        await self._kill.trigger(
                            f"position_divergence_{market_id}_{diff:.4f}",
                            {"local": float(local_qty), "broker": broker_qty},
                        )
                    except Exception as exc:  # pragma: no cover
                        log.exception("kill switch on divergence failed: %s", exc)

    async def _platforms_in_use(self) -> list[str]:
        # Read distinct platforms from open intents — keeps this loose
        # so it works without injecting a registry.
        try:
            rows = await self._db.get_open_intents()
            return sorted({r["platform"] for r in rows if r.get("platform")})
        except Exception:
            return []
