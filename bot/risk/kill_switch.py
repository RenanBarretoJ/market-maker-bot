"""Kill switch.

Watchdog that trips when any of the configured risk limits are breached:
daily PnL floor, total exposure, or market-data latency. Once tripped,
`is_active=True` and the `QuoteManager` must stop placing orders. The
switch never raises — any internal failure is logged and swallowed so a
bug in the risk module can't take the bot down.
"""
from __future__ import annotations

import time
from typing import Any

from bot.config import CONFIG
from bot.utils.logger import get_logger


log = get_logger(__name__)


class KillSwitch:
    """Evaluates risk limits and latches `is_active` on breach."""

    def __init__(self, config: dict[str, Any] | None = None, db: Any = None) -> None:
        cfg = (config or CONFIG).get("risk", {})
        self.max_daily_loss = float(cfg.get("max_daily_loss", -200))
        self.max_total_exposure = float(cfg.get("max_total_exposure", 500))
        self.max_latency_ms = float(cfg.get("max_latency_ms", 2000))
        self._db = db
        self._order_router: Any = None
        self._telegram: Any = None

        self.is_active: bool = False
        self.reason: str = ""
        self.tripped_at: float = 0.0

    def bind(self, *, order_router: Any = None, telegram: Any = None) -> None:
        """Late-bind order_router + telegram (both optional in Phase 1)."""
        if order_router is not None:
            self._order_router = order_router
        if telegram is not None:
            self._telegram = telegram

    def check(
        self,
        daily_pnl: float,
        total_exposure: float,
        latency_ms: float,
    ) -> bool:
        """Return True if any limit is breached (does not auto-trigger)."""
        try:
            if float(daily_pnl) <= self.max_daily_loss:
                return True
            if float(total_exposure) >= self.max_total_exposure:
                return True
            if float(latency_ms) >= self.max_latency_ms:
                return True
        except Exception as exc:
            log.exception("kill switch check failed: %s", exc)
        return False

    async def evaluate(
        self,
        daily_pnl: float,
        total_exposure: float,
        latency_ms: float,
    ) -> bool:
        """Run `check` and trigger if breached. Returns current `is_active`."""
        if self.is_active:
            return True
        if self.check(daily_pnl, total_exposure, latency_ms):
            reason = self._diagnose(daily_pnl, total_exposure, latency_ms)
            await self.trigger(reason, {
                "daily_pnl": daily_pnl,
                "total_exposure": total_exposure,
                "latency_ms": latency_ms,
            })
        return self.is_active

    def _diagnose(self, daily_pnl: float, exposure: float, latency_ms: float) -> str:
        reasons: list[str] = []
        if daily_pnl <= self.max_daily_loss:
            reasons.append(f"daily_loss={daily_pnl:.2f}<={self.max_daily_loss}")
        if exposure >= self.max_total_exposure:
            reasons.append(f"exposure={exposure:.2f}>={self.max_total_exposure}")
        if latency_ms >= self.max_latency_ms:
            reasons.append(f"latency={latency_ms:.0f}ms>={self.max_latency_ms}ms")
        return ",".join(reasons) or "unknown"

    async def trigger(self, reason: str, details: dict[str, Any] | None = None) -> None:
        """Trip the switch: cancel orders, persist event, alert. Never raises."""
        self.is_active = True
        self.reason = reason
        self.tripped_at = time.time()
        log.critical("KILL SWITCH TRIPPED: %s", reason)

        if self._order_router is not None:
            try:
                await self._order_router.cancel_all_orders()
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("cancel_all_orders on kill switch failed: %s", exc)

        if self._db is not None:
            try:
                await self._db.insert_risk_event(
                    event_type="kill_switch",
                    reason=reason,
                    details=details,
                )
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("persisting kill event failed: %s", exc)

        if self._telegram is not None:
            try:
                pnl = (details or {}).get("daily_pnl", 0.0)
                await self._telegram.send(
                    f"🚨 KILL SWITCH: {reason} | PnL dia: ${pnl:.2f}",
                    priority="CRITICAL",
                )
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("telegram on kill switch failed: %s", exc)

    def reset(self) -> None:
        log.warning("kill switch manually reset (was: %s)", self.reason)
        self.is_active = False
        self.reason = ""
        self.tripped_at = 0.0
