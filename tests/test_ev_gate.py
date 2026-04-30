"""EV gate tests (P0.5)."""
from __future__ import annotations

import pytest

from bot.risk.ev_gate import EvGate


def test_block_when_model_prob_missing_and_required():
    g = EvGate(min_edge_bps=0, fee_bps_per_side=50, require_model_prob=True)
    d = g.evaluate(
        side="BID", our_price=0.50,
        market_implied_prob=0.50, model_prob=None,
    )
    assert d.allow is False
    assert d.reason == "model_prob_missing_block"


def test_allow_when_model_prob_missing_and_not_required():
    g = EvGate(min_edge_bps=0, fee_bps_per_side=50, require_model_prob=False)
    d = g.evaluate(
        side="BID", our_price=0.50,
        market_implied_prob=0.50, model_prob=None,
    )
    assert d.allow is True
    assert d.reason == "model_prob_missing_allow_dry"


def test_block_when_net_edge_below_threshold():
    # model says 0.55, we bid 0.54 (edge=+1c=100bps), but fees=2*100=200bps.
    g = EvGate(min_edge_bps=0, fee_bps_per_side=100, require_model_prob=True)
    d = g.evaluate(
        side="BID", our_price=0.54,
        market_implied_prob=0.54, model_prob=0.55,
    )
    assert d.allow is False
    assert d.net_edge_bps == pytest.approx(-100.0)
    assert "below_min" in d.reason


def test_allow_when_net_edge_positive_after_costs():
    # model 0.60, bid 0.50 (edge=+10c=1000bps), fees small.
    g = EvGate(min_edge_bps=0, fee_bps_per_side=10, require_model_prob=True)
    d = g.evaluate(
        side="BID", our_price=0.50,
        market_implied_prob=0.55, model_prob=0.60,
    )
    assert d.allow is True
    assert d.edge_bps == pytest.approx(1000.0)
    assert d.net_edge_bps == pytest.approx(980.0)


def test_ask_side_edge_inverts_sign():
    # Selling YES @ 0.60 when truth is 0.50 => positive edge for ASK side.
    g = EvGate(min_edge_bps=0, fee_bps_per_side=10, require_model_prob=True)
    d_ask = g.evaluate(
        side="ASK", our_price=0.60,
        market_implied_prob=0.55, model_prob=0.50,
    )
    assert d_ask.allow is True
    assert d_ask.edge_bps == pytest.approx(1000.0)  # (0.60 - 0.50) * 10000


def test_decision_records_audit_fields():
    g = EvGate(min_edge_bps=50, fee_bps_per_side=20, require_model_prob=True)
    d = g.evaluate(
        side="BID", our_price=0.40,
        market_implied_prob=0.45, model_prob=0.55,
    )
    assert d.our_price == 0.40
    assert d.market_implied_prob == 0.45
    assert d.model_prob == 0.55
    assert d.edge == pytest.approx(0.15)
    assert d.cost_bps == pytest.approx(40.0)


def test_unknown_side_blocks():
    g = EvGate(require_model_prob=True)
    d = g.evaluate(
        side="WTF", our_price=0.5,
        market_implied_prob=0.5, model_prob=0.5,
    )
    assert d.allow is False
    assert "unknown_side" in d.reason
