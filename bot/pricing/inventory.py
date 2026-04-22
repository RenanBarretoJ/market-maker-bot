"""Inventory-aware quote adjustments.

Layered on top of `StoikovPricer`: the base model already skews quotes
toward unwind by shifting the reservation price, but we also need to
shrink order size as the book fills up so we never cross
`max_position`. This module exposes two pure helpers:

    - `compute_skew(inventory)` returns a unitless shift used to bias
      quotes beyond the Stoikov default (useful when `gamma*sigma^2*ttl`
      is too small to meaningfully move quotes).
    - `safe_order_size(inventory, side)` returns the largest size we can
      place on each side without breaching `max_position`.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from bot.config import InventoryConfig, get_config


_ZERO: Final[Decimal] = Decimal("0")
_ONE: Final[Decimal] = Decimal("1")


@dataclass(frozen=True)
class InventorySizing:
    """Result of a safe-sizing calculation for both sides of the book."""
    bid_size: Decimal
    ask_size: Decimal
    skew: Decimal  # signed: positive => push asks down / bids down (sell-heavy)


class InventoryManager:
    """Stateless helpers driven by `InventoryConfig`."""

    def __init__(self, config: InventoryConfig | None = None) -> None:
        self._cfg = config or get_config().inventory

    def compute_skew(self, inventory: Decimal) -> Decimal:
        """Return a skew factor in [-skew_scale, +skew_scale].

        Negative inventory (short) -> positive skew (favour buys).
        Positive inventory (long)  -> negative skew (favour sells).
        """
        max_pos = self._cfg.max_position
        if max_pos <= _ZERO:
            return _ZERO
        ratio = _clip((inventory - self._cfg.target) / max_pos, Decimal("-1"), _ONE)
        return -ratio * self._cfg.skew_scale

    def safe_order_size(self, inventory: Decimal, side: str) -> Decimal:
        """Largest size we can send on `side` without breaching max_position."""
        side = side.upper()
        if side not in {"BUY", "SELL"}:
            raise ValueError(f"side must be BUY or SELL, got {side!r}")

        base = self._cfg.base_order_size
        max_pos = self._cfg.max_position

        if side == "BUY":
            headroom = max_pos - inventory
        else:
            headroom = max_pos + inventory  # inventory may be negative

        headroom = max(headroom, _ZERO)
        size = min(base, headroom)

        if size < self._cfg.min_order_size:
            return _ZERO
        return size

    def sizing(self, inventory: Decimal) -> InventorySizing:
        """Combined helper used by `QuoteManager` each loop iteration."""
        return InventorySizing(
            bid_size=self.safe_order_size(inventory, "BUY"),
            ask_size=self.safe_order_size(inventory, "SELL"),
            skew=self.compute_skew(inventory),
        )


def _clip(value: Decimal, lo: Decimal, hi: Decimal) -> Decimal:
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value
