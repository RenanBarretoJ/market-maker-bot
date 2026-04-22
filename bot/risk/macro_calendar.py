"""Macro calendar — scheduled-event blackouts.

Currently only tracks the 2026 FOMC meeting dates. On the meeting day
and the preceding day, `is_blackout_day("fed_markets")` returns True so
`EventGuard.get_spread_multiplier` widens the spread to 3.0x.

Upgrade path: extend `EVENTS` (keyed by bucket) with CPI / NFP / FOMC
minutes as we start trading macro-sensitive markets.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any


FOMC_2026 = [
    date(2026, 1, 29),
    date(2026, 3, 19),
    date(2026, 5, 7),
    date(2026, 6, 18),
    date(2026, 7, 30),
    date(2026, 9, 17),
    date(2026, 11, 5),
    date(2026, 12, 17),
]


EVENTS: dict[str, dict[str, Any]] = {
    "fed_markets": {"description": "FOMC", "dates": FOMC_2026},
}


class MacroCalendar:
    """Fixed calendar with `is_blackout_day` + helper queries."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        # `enabled` lives in config.yaml -> macro_calendar.enabled; default off.
        self._enabled = bool((config or {}).get("enabled", True))

    def is_enabled(self) -> bool:
        return self._enabled

    def is_blackout_day(self, category: str | None) -> bool:
        if not self._enabled or not category:
            return False
        bucket = self._bucket_for(category)
        info = EVENTS.get(bucket)
        if info is None:
            return False
        today = date.today()
        for d in info["dates"]:
            if today == d or today == d - timedelta(days=1):
                return True
        return False

    def hours_to_next_event(self, category: str | None) -> float:
        bucket = self._bucket_for(category or "")
        info = EVENTS.get(bucket)
        if info is None:
            return float("inf")
        now = datetime.utcnow()
        future = [
            datetime.combine(d, datetime.min.time())
            for d in info["dates"]
            if d >= now.date()
        ]
        if not future:
            return float("inf")
        delta = future[0] - now
        return max(delta.total_seconds() / 3600.0, 0.0)

    def get_next_event_description(self, category: str | None) -> str:
        bucket = self._bucket_for(category or "")
        info = EVENTS.get(bucket)
        if info is None:
            return ""
        today = date.today()
        future = [d for d in info["dates"] if d >= today]
        if not future:
            return f"{info['description']} (sem datas futuras)"
        return f"{info['description']} em {future[0].isoformat()}"

    @staticmethod
    def _bucket_for(category: str) -> str:
        """Map a market category string to the EVENTS bucket name."""
        if not category:
            return ""
        c = category.lower()
        if "fed" in c or "fomc" in c or "rate" in c:
            return "fed_markets"
        if c.startswith("btc"):
            return "btc_markets"
        if c.startswith("eth"):
            return "eth_markets"
        return c
