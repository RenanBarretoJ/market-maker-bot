"""Deterministic client_order_id generation.

A client_order_id (clordid) is the identity of an *intent* to trade. It is
generated **before** the broker call and journaled to SQLite. The same
intent generated twice within the same tick (same nonce) yields the same
clordid, so that a network-level retry hits the broker as a duplicate
and is rejected — this is what gives us idempotency.

Format: ``mm-<24-hex>`` (26 chars). Stable across runs for the same input.
"""
from __future__ import annotations

import hashlib
import time
import uuid


_PREFIX = "mm"


def make_nonce() -> str:
    """Per-tick nonce used to scope a clordid to a single decision moment."""
    return f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}"


def make_clordid(
    *,
    market_id: str,
    side: str,
    price: float,
    size: float,
    nonce: str,
) -> str:
    """Return a deterministic clordid for the given (market, side, price, size, nonce).

    Same arguments => same id (so retries don't duplicate orders).
    Different ``nonce`` => different id (so two distinct decisions don't collide).
    """
    if not nonce:
        raise ValueError("nonce is required (use make_nonce())")
    raw = (
        f"{market_id}|{side.upper()}|"
        f"{round(float(price), 6):.6f}|{round(float(size), 6):.6f}|{nonce}"
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"{_PREFIX}-{digest}"
