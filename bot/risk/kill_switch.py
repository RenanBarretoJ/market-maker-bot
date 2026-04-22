"""Kill-switch: cuts trading when risk limits are breached.

Monitors four conditions each loop:

    1. Realized daily PnL below `daily_loss_limit`.
    2. Peak-to-trough drawdown below `max_drawdown`.
    3. Inventory exposure (|inventory| * mid) above `max_inventory_usd`.
    4. WebSocket / market-data latency above `max_latency_ms`.

When any limit trips, `tripped` flips to True, a `risk_event` row is
persisted, and the `QuoteManager` is expected to pull all orders. A
cooldown prevents flapping: once tripped, the switch stays on for
`cooldown_seconds` before it can be re-armed manually.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Iterable

from bot.config import RiskConfig, get_config
from bot.utils.logger import get_logger
from database.sqlite_db import RiskEventRecord, SQLiteDB


log = get_logger(__name__)


@dataclass
class RiskCheckResult:
    ok: bool
    breached: list[str] = field(default_factory=list)
    details: dict[str, str] = field(default_factory=dict)


class KillSwitch:
    """Evaluates risk limits and persists events when they trip."""

    def __init__(
        self,
        config: RiskConfig | None = None,
        db: SQLiteDB | None = None,
    ) -> None:
        self._cfg = config or get_config().risk
        self._db = db
        self._tripped: bool = False
        self._tripped_at: float = 0.0
        self._peak_pnl: Decimal = Decimal("0")
        self._reasons: list[str] = []

    @property
    def tripped(self) -> bool:
        return self._tripped

    @property
    def reasons(self) -> list[str]:
        return list(self._reasons)

    def update_peak(self, realized_pnl: Decimal) -> None:
        if realized_pnl > self._peak_pnl:
            self._peak_pnl = realized_pnl

    def check(
        self,
        *,
        realized_pnl: Decimal,
        inventory_usd: Decimal,
        latency_ms: float,
    ) -> RiskCheckResult:
        """Evaluate all limits; return a result (does not trip on its own)."""
        self.update_peak(realized_pnl)
        drawdown = realized_pnl - self._peak_pnl  # negative when drawing down

        breaches: list[str] = []
        details: dict[str, str] = {}

        if realized_pnl <= self._cfg.daily_loss_limit:
            breaches.append("daily_loss")
            details["daily_loss"] = (
                f"pnl={realized_pnl} <= limit={self._cfg.daily_loss_limit}"
            )
        if drawdown <= self._cfg.max_drawdown:
            breaches.append("drawdown")
            details["drawdown"] = (
                f"dd={drawdown} <= limit={self._cfg.max_drawdown}"
            )
        if abs(inventory_usd) >= self._cfg.max_inventory_usd:
            breaches.append("inventory")
            details["inventory"] = (
                f"|inv|={abs(inventory_usd)} >= limit={self._cfg.max_inventory_usd}"
            )
        if latency_ms >= self._cfg.max_latency_ms:
            breaches.append("latency")
            details["latency"] = (
                f"lat={latency_ms}ms >= limit={self._cfg.max_latency_ms}ms"
            )

        return RiskCheckResult(ok=not breaches, breached=breaches, details=details)

    async def evaluate(
        self,
        *,
        realized_pnl: Decimal,
        inventory_usd: Decimal,
        latency_ms: float,
    ) -> RiskCheckResult:
        """Check limits and trip the switch if any are breached."""
        if self._tripped and self._in_cooldown():
            return RiskCheckResult(ok=False, breached=list(self._reasons))

        result = self.check(
            realized_pnl=realized_pnl,
            inventory_usd=inventory_usd,
            latency_ms=latency_ms,
        )
        if not result.ok:
            await self._trip(result.breached, result.details)
        return result

    async def _trip(self, reasons: Iterable[str], details: dict[str, str]) -> None:
        reasons_list = list(reasons)
        self._tripped = True
        self._tripped_at = time.time()
        self._reasons = reasons_list
        log.error("KILL SWITCH TRIPPED: %s | %s", reasons_list, details)
        if self._db is not None:
            await self._db.insert_risk_event(RiskEventRecord(
                kind="kill_switch",
                severity="critical",
                message=f"tripped: {','.join(reasons_list)}",
                metadata={"reasons": reasons_list, "details": details},
            ))

    def _in_cooldown(self) -> bool:
        if self._tripped_at == 0.0:
            return False
        return (time.time() - self._tripped_at) < self._cfg.cooldown_seconds

    def reset(self) -> None:
        """Manually re-arm the switch (operator action)."""
        log.warning("kill switch manually reset after reasons=%s", self._reasons)
        self._tripped = False
        self._tripped_at = 0.0
        self._reasons = []
