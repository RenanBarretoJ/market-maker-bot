"""Event guard — per-market pause + spread multiplier.

Coordinates transient trading pauses (e.g. while a news shock settles)
and widens spreads when structural risk is elevated (near expiry, during
a macro blackout, or during a news cooldown). `get_spread_multiplier`
is consulted by `QuoteManager` every tick so the bot degrades gracefully
instead of flipping between "trade normally" and "don't trade at all".
"""
from __future__ import annotations

import time
from typing import Any

from bot.config import CONFIG
from bot.data.market_registry import MarketRegistry
from bot.utils.logger import get_logger


log = get_logger(__name__)


class EventGuard:
    """Tracks temporary pauses and multi-factor spread widening."""

    def __init__(
        self,
        registry: MarketRegistry,
        db: Any = None,
        macro_calendar: Any = None,
        news_monitor: Any = None,
    ) -> None:
        self._registry = registry
        self._db = db
        self._macro = macro_calendar
        self._news = news_monitor
        risk = CONFIG.get("risk", {})
        self._pre_expiry_hours = float(risk.get("pre_expiry_pause_hours", 48))
        self._news_pause_seconds = float(risk.get("news_pause_seconds", 60))
        self._pauses: dict[str, float] = {}  # market_id -> resume_ts
        self._global_pause_until: float = 0.0

    # ---------- pause management ----------

    def is_paused(self, market_id: str) -> bool:
        now = time.time()
        if self._global_pause_until > now:
            return True
        resume_at = self._pauses.get(market_id, 0.0)
        if resume_at > now:
            return True
        if resume_at and resume_at <= now:
            self._pauses.pop(market_id, None)
        return False

    def pause_market(self, market_id: str, seconds: float, reason: str = "") -> None:
        resume_at = time.time() + float(seconds)
        self._pauses[market_id] = resume_at
        log.warning("event_guard: pausing %s for %.0fs (%s)",
                    market_id, seconds, reason or "manual")
        self._persist("pause_market", reason, {
            "market_id": market_id, "seconds": seconds,
        })

    def pause_all(self, seconds: float, reason: str = "") -> None:
        self._global_pause_until = max(self._global_pause_until,
                                       time.time() + float(seconds))
        log.warning("event_guard: pausing ALL markets for %.0fs (%s)",
                    seconds, reason or "manual")
        self._persist("pause_all", reason, {"seconds": seconds})

    def resume_market(self, market_id: str) -> None:
        self._pauses.pop(market_id, None)

    def resume_all(self) -> None:
        self._global_pause_until = 0.0
        self._pauses.clear()

    # ---------- structural widening ----------

    def check_pre_expiry(self, market_id: str, ttl_hours: float) -> dict[str, float]:
        """Near expiry, widen spread and shrink size."""
        if ttl_hours < self._pre_expiry_hours:
            return {"spread_multiplier": 2.0, "size_multiplier": 0.5}
        return {"spread_multiplier": 1.0, "size_multiplier": 1.0}

    def get_spread_multiplier(self, market_id: str) -> float:
        multiplier = 1.0

        market = self._registry.get_market(market_id)
        category = ""
        if market is not None:
            category = str(market.get("category") or "")
            ttl = self._registry.time_to_expiry_hours(market_id)
            pre = self.check_pre_expiry(market_id, ttl)
            if pre["spread_multiplier"] > multiplier:
                multiplier = pre["spread_multiplier"]

        if self._macro is not None:
            try:
                if self._macro.is_blackout_day(category):
                    multiplier = max(multiplier, 3.0)
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("macro blackout check failed: %s", exc)

        if self._news is not None:
            try:
                if self._news.is_cooling_down(category):
                    multiplier = max(multiplier, 2.0)
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("news cooldown check failed: %s", exc)

        return multiplier

    def get_size_multiplier(self, market_id: str) -> float:
        market = self._registry.get_market(market_id)
        if market is None:
            return 1.0
        ttl = self._registry.time_to_expiry_hours(market_id)
        return self.check_pre_expiry(market_id, ttl)["size_multiplier"]

    # ---------- persistence ----------

    def _persist(self, event_type: str, reason: str, details: dict[str, Any]) -> None:
        if self._db is None:
            return
        import asyncio
        try:
            asyncio.create_task(self._db.insert_risk_event(
                event_type=event_type, reason=reason, details=details,
            ))
        except RuntimeError:
            # No running event loop (e.g. in tests) -> silently skip persistence.
            pass
