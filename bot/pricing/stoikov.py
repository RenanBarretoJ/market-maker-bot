"""Avellaneda-Stoikov market-making model.

Implements the classic reservation-price + optimal-spread formulas from
Avellaneda & Stoikov (2008). All arithmetic uses `Decimal` so the output
can be compared safely against Polymarket's tick size without float drift.

Formulas (continuous-time approximation):
    r(s, q, t)  = s - q * gamma * sigma^2 * (T - t)
    delta       = gamma * sigma^2 * (T - t) / 2 + (1/gamma) * ln(1 + gamma/k)
    bid         = r - delta
    ask         = r + delta

where `s` is the mid price, `q` is signed inventory, `T - t` is time to
horizon in the same units as sigma, and `k` is order-book intensity.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_UP, getcontext
from typing import Final

from bot.config import PricingConfig, get_config


getcontext().prec = 28

_ZERO: Final[Decimal] = Decimal("0")
_ONE: Final[Decimal] = Decimal("1")
_TWO: Final[Decimal] = Decimal("2")
_HALF: Final[Decimal] = Decimal("0.5")
_PRICE_FLOOR: Final[Decimal] = Decimal("0.001")
_PRICE_CEILING: Final[Decimal] = Decimal("0.999")


@dataclass(frozen=True)
class Quote:
    """A pair of bid/ask prices plus the reservation price used to derive them."""
    bid: Decimal
    ask: Decimal
    reservation: Decimal
    half_spread: Decimal

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    @property
    def mid(self) -> Decimal:
        return (self.ask + self.bid) / _TWO


class StoikovPricer:
    """Stateless Avellaneda-Stoikov pricer driven by `PricingConfig`."""

    def __init__(self, config: PricingConfig | None = None) -> None:
        self._cfg = config or get_config().pricing

    @property
    def tick_size(self) -> Decimal:
        return self._cfg.tick_size

    def compute_quotes(
        self,
        mid: Decimal,
        inventory: Decimal,
        sigma: Decimal,
        ttl_hours: Decimal | None = None,
    ) -> Quote:
        """Return the optimal bid/ask quotes for the given market state."""
        if mid <= _ZERO:
            raise ValueError("mid must be positive")
        if sigma < _ZERO:
            raise ValueError("sigma must be non-negative")

        ttl = ttl_hours if ttl_hours is not None else self._cfg.default_ttl_hours
        if ttl <= _ZERO:
            ttl = Decimal("0.0001")  # avoid zero horizon collapsing spread

        gamma = self._cfg.gamma
        k = self._cfg.k
        sigma_sq = sigma * sigma

        reservation = mid - inventory * gamma * sigma_sq * ttl

        inventory_term = gamma * sigma_sq * ttl / _TWO
        liquidity_term = (_ONE / gamma) * _ln(_ONE + gamma / k)
        half_spread = inventory_term + liquidity_term

        half_spread = _clip(
            half_spread,
            self._cfg.min_spread / _TWO,
            self._cfg.max_spread / _TWO,
        )

        bid_raw = reservation - half_spread
        ask_raw = reservation + half_spread

        bid = _round_to_tick(bid_raw, self._cfg.tick_size, direction="down")
        ask = _round_to_tick(ask_raw, self._cfg.tick_size, direction="up")

        bid = _clip(bid, _PRICE_FLOOR, _PRICE_CEILING)
        ask = _clip(ask, _PRICE_FLOOR, _PRICE_CEILING)

        if ask <= bid:
            ask = _clip(bid + self._cfg.tick_size, _PRICE_FLOOR, _PRICE_CEILING)
            if ask <= bid:
                bid = _clip(ask - self._cfg.tick_size, _PRICE_FLOOR, _PRICE_CEILING)

        return Quote(
            bid=bid,
            ask=ask,
            reservation=_clip(reservation, _PRICE_FLOOR, _PRICE_CEILING),
            half_spread=half_spread,
        )


def _ln(value: Decimal) -> Decimal:
    if value <= _ZERO:
        raise ValueError("ln domain error")
    return value.ln()


def _clip(value: Decimal, lo: Decimal, hi: Decimal) -> Decimal:
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value


def _round_to_tick(value: Decimal, tick: Decimal, direction: str) -> Decimal:
    if tick <= _ZERO:
        return value
    rounding = ROUND_DOWN if direction == "down" else ROUND_UP
    ticks = (value / tick).to_integral_value(rounding=rounding)
    return ticks * tick
