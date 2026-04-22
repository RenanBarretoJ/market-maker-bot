"""Avellaneda-Stoikov pricing.

Given mid price, signed inventory, realised volatility and time-to-expiry,
returns the optimal (bid, ask) pair using the continuous-time
Avellaneda-Stoikov model. All arithmetic is float64 for speed — the
caller can round to tick size if needed.

Reservation price:    r = mid - inventory * gamma * sigma^2 * T
Optimal half-spread:  d = gamma * sigma^2 * T + (2/gamma) * ln(1 + gamma/kappa)
Quotes:               bid = max(0.01, r - d/2);  ask = min(0.99, r + d/2)

`gamma`  — risk aversion (higher => bigger skew toward unwind).
`kappa`  — order-book intensity (higher => tighter spread).
Output is clipped to Polymarket's probability range [0.01, 0.99].
"""
from __future__ import annotations

import math


class StoikovModel:
    """Stateless Avellaneda-Stoikov pricer."""

    def __init__(self, gamma: float = 0.1, kappa: float = 1.5) -> None:
        if gamma <= 0:
            raise ValueError("gamma must be positive")
        if kappa <= 0:
            raise ValueError("kappa must be positive")
        self.gamma = float(gamma)
        self.kappa = float(kappa)

    def compute_quotes(
        self,
        mid: float,
        inventory: float,
        sigma: float,
        ttl_hours: float,
    ) -> tuple[float, float]:
        """Return `(bid, ask)` for the given market state.

        `mid`       — best estimate of fair value, in [0, 1].
        `inventory` — signed position (positive == long YES).
        `sigma`     — per-hour volatility of the mid (stdev of log-returns).
        `ttl_hours` — hours until market resolution; floored at 0.25 (15min)
                      because Stoikov's spread term collapses as T → 0.
        """
        if mid <= 0:
            raise ValueError("mid must be positive")
        if sigma < 0:
            raise ValueError("sigma must be non-negative")

        T = max(float(ttl_hours), 0.25)
        gamma = self.gamma
        kappa = self.kappa
        sigma_sq = float(sigma) * float(sigma)

        r = float(mid) - float(inventory) * gamma * sigma_sq * T
        delta = gamma * sigma_sq * T + (2.0 / gamma) * math.log(1.0 + gamma / kappa)

        bid = max(0.01, r - delta / 2.0)
        ask = min(0.99, r + delta / 2.0)

        # Ensure bid < ask even under extreme clipping.
        if ask <= bid:
            ask = min(0.99, bid + 0.01)
            if ask <= bid:
                bid = max(0.01, ask - 0.01)

        return float(bid), float(ask)
