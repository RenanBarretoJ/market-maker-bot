"""EV gate.

Refuses to send orders unless we have an explicit, signed estimate of
edge after costs. **Without a calibrated ``model_prob``, no live order
is allowed** — this is intentional. We prefer not to trade than to
trade with an imaginary edge.

Wiring:

  * ``min_edge_bps``        — required net edge (signed bps after costs)
  * ``fee_bps_per_side``    — fee model; round-trip cost = 2 * fee
  * ``require_model_prob``  — when True (LIVE), block if model_prob is None.
                              when False (DRY_RUN), allow but log the gap
                              so we keep exercising the pipeline.

EV semantics:

  * Buying YES @ ``our_price`` when true probability is ``p``:
        edge = p - our_price        (in probability units, [-1, 1])
  * Selling YES @ ``our_price`` (= buying NO):
        edge = our_price - p

We multiply by 10_000 to express in basis points and subtract
``2 * fee_bps_per_side`` as a coarse round-trip cost. A real cost model
(slippage + fee schedule) belongs in Phase 4.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class EvDecision:
    allow: bool
    reason: str
    model_prob: float | None
    market_implied_prob: float
    our_price: float
    edge: float | None              # in probability units
    edge_bps: float | None
    cost_bps: float
    net_edge_bps: float | None


class EvGate:
    def __init__(
        self,
        *,
        min_edge_bps: float = 0.0,
        fee_bps_per_side: float = 50.0,   # 0.5% default; override by exchange
        require_model_prob: bool = True,
    ) -> None:
        self.min_edge_bps = float(min_edge_bps)
        self.fee_bps_per_side = float(fee_bps_per_side)
        self.require_model_prob = bool(require_model_prob)

    def evaluate(
        self,
        *,
        side: str,
        our_price: float,
        market_implied_prob: float,
        model_prob: float | None,
    ) -> EvDecision:
        cost_bps = 2.0 * self.fee_bps_per_side

        if model_prob is None:
            return EvDecision(
                allow=not self.require_model_prob,
                reason=("model_prob_missing_block" if self.require_model_prob
                        else "model_prob_missing_allow_dry"),
                model_prob=None,
                market_implied_prob=float(market_implied_prob),
                our_price=float(our_price),
                edge=None, edge_bps=None,
                cost_bps=cost_bps, net_edge_bps=None,
            )

        side_u = side.upper()
        if side_u in ("BID", "BUY"):
            edge = float(model_prob) - float(our_price)
        elif side_u in ("ASK", "SELL"):
            edge = float(our_price) - float(model_prob)
        else:
            return EvDecision(
                allow=False, reason=f"unknown_side_{side!r}",
                model_prob=float(model_prob),
                market_implied_prob=float(market_implied_prob),
                our_price=float(our_price),
                edge=None, edge_bps=None,
                cost_bps=cost_bps, net_edge_bps=None,
            )

        edge_bps = edge * 10_000.0
        net_bps = edge_bps - cost_bps
        allow = net_bps >= self.min_edge_bps
        return EvDecision(
            allow=allow,
            reason=("ok" if allow else f"net_edge_{net_bps:.1f}bps_below_min_{self.min_edge_bps:.1f}"),
            model_prob=float(model_prob),
            market_implied_prob=float(market_implied_prob),
            our_price=float(our_price),
            edge=edge,
            edge_bps=edge_bps,
            cost_bps=cost_bps,
            net_edge_bps=net_bps,
        )
