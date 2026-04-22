"""Inventory manager.

Tracks the signed net position per market and exposes two helpers used
each tick: a normalized skew factor (used to bias quotes further toward
unwind) and a safe-order-size function that shrinks orders as we
approach `max_per_market`. The scaling is piecewise so the bot goes
zero-size at the limit rather than lurching through it on a single fill.
"""
from __future__ import annotations

from bot.config import CONFIG


class InventoryManager:
    """Per-market position ledger + risk-aware size helpers."""

    def __init__(self, max_per_market: float | None = None) -> None:
        if max_per_market is None:
            max_per_market = float(CONFIG["risk"]["max_per_market"])
        if max_per_market <= 0:
            raise ValueError("max_per_market must be positive")
        self.max_per_market = float(max_per_market)
        self._inventory: dict[str, float] = {}

    def update(self, market_id: str, side: str, size: float) -> float:
        """Apply a fill. BID (bought YES) adds, ASK (sold YES) subtracts."""
        side = side.lower()
        current = self._inventory.get(market_id, 0.0)
        if side in ("bid", "buy"):
            current += float(size)
        elif side in ("ask", "sell"):
            current -= float(size)
        else:
            raise ValueError(f"side must be bid/ask, got {side!r}")
        self._inventory[market_id] = current
        return current

    def get_inventory(self, market_id: str) -> float:
        return self._inventory.get(market_id, 0.0)

    def set_inventory(self, market_id: str, value: float) -> None:
        self._inventory[market_id] = float(value)

    def get_skew_factor(self, market_id: str) -> float:
        """Return inventory / max_per_market, clipped to [-1, 1]."""
        ratio = self._inventory.get(market_id, 0.0) / self.max_per_market
        return max(-1.0, min(1.0, ratio))

    def safe_order_size(self, market_id: str, base_size: float) -> float:
        """Scale down `base_size` linearly as we approach `max_per_market`.

        0%   full (1.0x),  50% -> 0.7x,  80% -> 0.3x,  100% -> 0.
        Applied only to the side that *increases* exposure; callers handle
        side selection.
        """
        abs_ratio = min(1.0, abs(self._inventory.get(market_id, 0.0)) / self.max_per_market)
        if abs_ratio >= 1.0:
            scale = 0.0
        elif abs_ratio >= 0.8:
            scale = 0.3
        elif abs_ratio >= 0.5:
            scale = 0.7
        else:
            scale = 1.0
        return float(base_size) * scale

    def all_inventories(self) -> dict[str, float]:
        return dict(self._inventory)
