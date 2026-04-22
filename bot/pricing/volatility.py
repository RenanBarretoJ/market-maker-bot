"""Rolling realized-volatility estimator.

Maintains one window per token_id and returns the realized sigma (stdev
of log-returns) scaled to the configured `window_seconds` horizon. Used
by the Stoikov pricer as the `sigma` input. Kept in-memory only; on
restart it re-learns from the WebSocket stream.
"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Deque

from bot.config import VolatilityConfig, get_config


@dataclass
class _Sample:
    ts: float
    price: float


@dataclass
class _State:
    samples: Deque[_Sample] = field(default_factory=deque)
    sigma: Decimal = Decimal("0")


class VolatilityEstimator:
    """Rolling stdev of log-returns over `window_seconds`, per token."""

    def __init__(self, config: VolatilityConfig | None = None) -> None:
        self._cfg = config or get_config().volatility
        self._state: dict[str, _State] = {}

    def update(self, token_id: str, price: Decimal | float) -> Decimal:
        """Add a new observation and return the updated sigma."""
        price_f = float(price)
        if price_f <= 0 or not math.isfinite(price_f):
            return self.get(token_id)

        now = time.time()
        state = self._state.setdefault(token_id, _State())
        state.samples.append(_Sample(ts=now, price=price_f))

        cutoff = now - float(self._cfg.window_seconds)
        while state.samples and state.samples[0].ts < cutoff:
            state.samples.popleft()

        if len(state.samples) < 3:
            return state.sigma

        prices = [s.price for s in state.samples]
        returns: list[float] = []
        for i in range(1, len(prices)):
            prev, curr = prices[i - 1], prices[i]
            if prev <= 0 or curr <= 0:
                continue
            returns.append(math.log(curr / prev))

        if len(returns) < 2:
            return state.sigma

        mean = sum(returns) / len(returns)
        var = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
        sigma = math.sqrt(var)

        sigma_dec = Decimal(str(sigma))
        sigma_dec = _clip(sigma_dec, self._cfg.min_sigma, self._cfg.max_sigma)
        state.sigma = sigma_dec
        return sigma_dec

    def get(self, token_id: str) -> Decimal:
        state = self._state.get(token_id)
        if state is None or state.sigma == Decimal("0"):
            return self._cfg.min_sigma
        return state.sigma

    def reset(self, token_id: str | None = None) -> None:
        if token_id is None:
            self._state.clear()
        else:
            self._state.pop(token_id, None)


def _clip(value: Decimal, lo: Decimal, hi: Decimal) -> Decimal:
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value
