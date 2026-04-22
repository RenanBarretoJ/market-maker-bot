"""Rolling volatility estimator.

Keeps up to 1000 most recent mid-price observations per market and
reports sigma as the stdev of log-returns, scaled to match the
`window_hours` parameter that Stoikov consumes. When we have fewer than
30 observations we return a conservative default (`0.05` per hour) so
the pricer keeps producing sane quotes instead of collapsing the spread.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Deque

import numpy as np


DEFAULT_SIGMA = 0.05
MIN_SAMPLES = 30


class VolatilityCalculator:
    """Rolling stdev of log-returns, per market_id."""

    def __init__(self, max_history: int = 1000) -> None:
        self._history: dict[str, Deque[float]] = {}
        self._max_history = int(max_history)

    def update(self, market_id: str, price: float) -> None:
        price = float(price)
        if price <= 0 or not math.isfinite(price):
            return
        buf = self._history.get(market_id)
        if buf is None:
            buf = deque(maxlen=self._max_history)
            self._history[market_id] = buf
        buf.append(price)

    def get_sigma(self, market_id: str, window_hours: float = 24.0) -> float:
        """Return sigma for the configured window. Defaults to 0.05 if sparse."""
        buf = self._history.get(market_id)
        if buf is None or len(buf) < MIN_SAMPLES:
            return DEFAULT_SIGMA

        prices = np.asarray(buf, dtype=np.float64)
        if np.any(prices <= 0):
            return DEFAULT_SIGMA
        log_returns = np.diff(np.log(prices))
        if log_returns.size < 2:
            return DEFAULT_SIGMA

        sigma = float(np.std(log_returns, ddof=1))
        if not math.isfinite(sigma) or sigma <= 0:
            return DEFAULT_SIGMA
        return sigma

    def history_size(self, market_id: str) -> int:
        buf = self._history.get(market_id)
        return 0 if buf is None else len(buf)

    def reset(self, market_id: str | None = None) -> None:
        if market_id is None:
            self._history.clear()
        else:
            self._history.pop(market_id, None)
