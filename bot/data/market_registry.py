"""Market registry.

Single source of truth for *which* markets the bot trades on. Reads the
`platforms.polymarket.markets` and `platforms.kalshi.markets` lists from
`config.yaml` and lets other modules look up per-market metadata
(platform, category, TTL, overrides). Also supports runtime mutation
so the dashboard's control plane can add/remove markets.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from bot.config import CONFIG
from bot.execution.tick_size import DEFAULT_TICK


class MarketRegistry:
    """In-memory index of configured markets, keyed by `market_id`."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        cfg = config or CONFIG
        self._markets: dict[str, dict[str, Any]] = {}
        for platform_name, block in (cfg.get("platforms") or {}).items():
            if not block.get("enabled"):
                continue
            for m in block.get("markets") or []:
                if not m or not m.get("id"):
                    continue
                entry = {
                    "id": m["id"],
                    "platform": platform_name,
                    "category": m.get("category", ""),
                    "description": m.get("description", ""),
                    "tick_interval_override": m.get("tick_interval_override"),
                    "min_edge_override": m.get("min_edge_override"),
                    "tick_size": m.get("tick_size"),  # None => use default
                    "resolution_at": m.get("resolution_at"),  # ISO timestamp if fixed
                }
                self._markets[entry["id"]] = entry

    def get_all_markets(self) -> list[dict[str, Any]]:
        return list(self._markets.values())

    def get_market(self, market_id: str) -> dict[str, Any] | None:
        return self._markets.get(market_id)

    def add_market(self, market_id: str, platform: str, category: str = "") -> None:
        self._markets[market_id] = {
            "id": market_id,
            "platform": platform,
            "category": category,
            "description": "",
            "tick_interval_override": None,
            "min_edge_override": None,
            "tick_size": None,
            "resolution_at": None,
        }

    def remove_market(self, market_id: str) -> None:
        self._markets.pop(market_id, None)

    def time_to_expiry_hours(self, market_id: str) -> float:
        """Return hours until expiry. 15min/5min markets are rolling → 0.25/0.0833."""
        m = self._markets.get(market_id)
        if m is None:
            return 24.0

        category = (m.get("category") or "").lower()
        if "5min" in category:
            return 5.0 / 60.0
        if "15min" in category:
            return 15.0 / 60.0
        if "1h" in category:
            return 1.0
        if "daily" in category:
            return 24.0

        iso = m.get("resolution_at")
        if iso:
            try:
                target = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
                if target.tzinfo is None:
                    target = target.replace(tzinfo=timezone.utc)
                now = datetime.now(timezone.utc)
                delta = (target - now).total_seconds() / 3600.0
                return max(delta, 0.0)
            except (ValueError, TypeError):
                pass

        return 24.0

    def is_near_expiry(self, market_id: str, threshold_hours: float = 48.0) -> bool:
        return self.time_to_expiry_hours(market_id) < threshold_hours

    def get_tick_size(self, market_id: str) -> float:
        """Per-market tick size, falling back to ``DEFAULT_TICK`` (0.01).

        Polymarket markets occasionally use 0.001 at extreme probabilities;
        Kalshi uses 0.01 throughout. Override per market via the YAML key
        ``tick_size`` (e.g. ``tick_size: 0.001``).
        """
        m = self._markets.get(market_id)
        if m is None:
            return DEFAULT_TICK
        ts = m.get("tick_size")
        if ts is None:
            return DEFAULT_TICK
        try:
            value = float(ts)
        except (TypeError, ValueError):
            return DEFAULT_TICK
        return value if value > 0 else DEFAULT_TICK
