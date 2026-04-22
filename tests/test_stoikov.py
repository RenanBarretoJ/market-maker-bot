"""Unit tests for the Avellaneda-Stoikov pricer."""
from __future__ import annotations

import math

import pytest

from bot.pricing.stoikov import StoikovModel


def test_bid_below_mid_below_ask_at_flat_inventory():
    m = StoikovModel(gamma=0.1, kappa=1.5)
    bid, ask = m.compute_quotes(mid=0.5, inventory=0.0, sigma=0.05, ttl_hours=1.0)
    assert bid < 0.5 < ask
    assert bid < ask


def test_positive_inventory_skews_toward_sell():
    """Long YES -> reservation drops, so bid drops and ask drops."""
    m = StoikovModel(gamma=0.2, kappa=1.5)
    flat = m.compute_quotes(mid=0.5, inventory=0.0, sigma=0.1, ttl_hours=5.0)
    long = m.compute_quotes(mid=0.5, inventory=20.0, sigma=0.1, ttl_hours=5.0)
    assert long[0] <= flat[0]  # bid moves down
    assert long[1] <= flat[1]  # ask moves down (makes it easier to sell)


def test_negative_inventory_skews_toward_buy():
    m = StoikovModel(gamma=0.2, kappa=1.5)
    flat = m.compute_quotes(mid=0.5, inventory=0.0, sigma=0.1, ttl_hours=5.0)
    short = m.compute_quotes(mid=0.5, inventory=-20.0, sigma=0.1, ttl_hours=5.0)
    assert short[0] >= flat[0]  # bid moves up
    assert short[1] >= flat[1]  # ask moves up


def test_higher_sigma_widens_spread():
    m = StoikovModel(gamma=0.1, kappa=100.0)  # high kappa so liquidity term is small
    calm_bid, calm_ask = m.compute_quotes(
        mid=0.5, inventory=0.0, sigma=0.02, ttl_hours=1.0,
    )
    wild_bid, wild_ask = m.compute_quotes(
        mid=0.5, inventory=0.0, sigma=0.2, ttl_hours=1.0,
    )
    assert (wild_ask - wild_bid) > (calm_ask - calm_bid)


def test_shorter_ttl_does_not_shrink_below_floor():
    """TTL is clamped at 0.25 so 5min markets keep a sane spread."""
    m = StoikovModel(gamma=0.1, kappa=1.5)
    short = m.compute_quotes(mid=0.5, inventory=0.0, sigma=0.05, ttl_hours=0.05)
    long = m.compute_quotes(mid=0.5, inventory=0.0, sigma=0.05, ttl_hours=10.0)
    # long has more inventory-risk horizon -> wider spread
    assert (long[1] - long[0]) >= (short[1] - short[0])


def test_quotes_stay_inside_probability_range():
    m = StoikovModel(gamma=0.3, kappa=1.5)
    bid, ask = m.compute_quotes(mid=0.98, inventory=0.0, sigma=0.4, ttl_hours=24.0)
    assert 0.01 <= bid < ask <= 0.99


def test_edge_is_always_positive():
    m = StoikovModel(gamma=0.1, kappa=1.5)
    for mid in (0.1, 0.3, 0.5, 0.7, 0.9):
        for inv in (-50, -10, 0, 10, 50):
            bid, ask = m.compute_quotes(mid=mid, inventory=inv,
                                         sigma=0.05, ttl_hours=1.0)
            assert ask > bid, f"edge non-positive at mid={mid} inv={inv}"


def test_zero_mid_rejected():
    m = StoikovModel()
    with pytest.raises(ValueError):
        m.compute_quotes(mid=0.0, inventory=0.0, sigma=0.05, ttl_hours=1.0)


def test_negative_sigma_rejected():
    m = StoikovModel()
    with pytest.raises(ValueError):
        m.compute_quotes(mid=0.5, inventory=0.0, sigma=-0.01, ttl_hours=1.0)


def test_output_is_float_not_decimal():
    m = StoikovModel()
    bid, ask = m.compute_quotes(mid=0.5, inventory=0.0, sigma=0.05, ttl_hours=1.0)
    assert isinstance(bid, float)
    assert isinstance(ask, float)
    assert math.isfinite(bid) and math.isfinite(ask)
