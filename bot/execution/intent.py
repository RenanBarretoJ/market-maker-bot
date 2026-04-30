"""Order intent metadata.

`OrderIntentMeta` is the audit envelope that travels with every quote
from the signal layer (`QuoteManager`) to the execution layer
(`OrderRouter`). The router persists these fields in `order_intents` so
that — months later — we can reconstruct *why* a given order was placed.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class OrderIntentMeta:
    """Per-tick decision provenance, journaled with every order intent."""

    nonce: str                            # one per tick; same nonce => same clordid
    model_prob: float | None              # None if model not calibrated yet
    market_implied_prob: float            # mid (or model of book mid)
    expected_edge_bps: float              # from EV gate (signed; positive = good)
    cost_bps: float                       # round-trip cost estimate

    def as_dict(self) -> dict[str, object]:
        return {
            "nonce": self.nonce,
            "model_prob": self.model_prob,
            "market_implied_prob": self.market_implied_prob,
            "expected_edge_bps": self.expected_edge_bps,
            "cost_bps": self.cost_bps,
        }
