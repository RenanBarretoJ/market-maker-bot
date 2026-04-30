"""Tick-size guard.

Polymarket and Kalshi reject orders with prices off the market's tick
grid. We round our quotes to the nearest valid tick BEFORE journaling
the intent so:

  * the broker never rejects an off-tick price,
  * the rounded price is what we record in `order_intents` and what
    drives the deterministic ``client_order_id`` — keeping idempotency
    intact across retries,
  * dry-run prices match the prices live would actually post.

Rounding is half-even ("banker's") to avoid systematic bias toward
either side of the book; for binary markets at probability 0.5 it does
not matter, but at extremes (0.01 / 0.99) it keeps fills symmetric.

Default tick is 0.01 (1 cent). Per-market overrides come from
``MarketRegistry.get_tick_size``.
"""
from __future__ import annotations

import math


DEFAULT_TICK = 0.01
PRICE_MIN = 0.01
PRICE_MAX = 0.99


def round_to_tick(price: float, tick: float = DEFAULT_TICK) -> float:
    """Round a price to the nearest tick, half-to-even, clipped to [0.01, 0.99].

    Accepts any non-negative tick > 0; raises ``ValueError`` otherwise so
    a misconfiguration crashes loudly at the call site instead of producing
    silently-wrong prices.
    """
    if tick <= 0:
        raise ValueError(f"tick must be > 0, got {tick}")
    if not math.isfinite(price):
        raise ValueError(f"price must be finite, got {price}")
    # Use round() with the appropriate decimal scale so .005 ties resolve
    # via Python's banker's rounding rather than cumulative float error.
    n = round(price / tick)
    rounded = n * tick
    # Snap to the tick grid to nuke trailing float noise (e.g. 0.01 * 7 == 0.06999...).
    decimals = max(0, -int(math.floor(math.log10(tick))))
    rounded = round(rounded, decimals + 2)
    if rounded < PRICE_MIN:
        rounded = PRICE_MIN
    elif rounded > PRICE_MAX:
        rounded = PRICE_MAX
    return rounded


def is_on_tick(price: float, tick: float = DEFAULT_TICK,
               atol: float = 1e-9) -> bool:
    """True iff ``price`` is within ``atol`` of a multiple of ``tick``."""
    if tick <= 0:
        raise ValueError(f"tick must be > 0, got {tick}")
    n = round(price / tick)
    return abs(n * tick - price) <= atol


def clip_price(price: float) -> float:
    """Clip a price to the [0.01, 0.99] probability range. No tick rounding."""
    if not math.isfinite(price):
        raise ValueError(f"price must be finite, got {price}")
    if price < PRICE_MIN:
        return PRICE_MIN
    if price > PRICE_MAX:
        return PRICE_MAX
    return float(price)
