"""Unit tests for the Avellaneda-Stoikov pricer."""
from __future__ import annotations

from decimal import Decimal

import pytest

from bot.config import PricingConfig
from bot.pricing.stoikov import StoikovPricer


def _cfg(**overrides) -> PricingConfig:
    base = dict(
        gamma=Decimal("0.5"),
        k=Decimal("1.5"),
        min_spread=Decimal("0.002"),
        max_spread=Decimal("0.2"),
        tick_size=Decimal("0.001"),
        default_ttl_hours=Decimal("24"),
    )
    base.update(overrides)
    return PricingConfig(**base)


def test_symmetric_quote_when_inventory_zero():
    pricer = StoikovPricer(_cfg())
    q = pricer.compute_quotes(
        mid=Decimal("0.5"),
        inventory=Decimal("0"),
        sigma=Decimal("0.05"),
        ttl_hours=Decimal("1"),
    )
    # Reservation equals mid when inventory is flat.
    assert q.reservation == pytest.approx(Decimal("0.5"), abs=Decimal("0.001"))
    # Quotes are symmetric around mid, within tick rounding.
    bid_gap = Decimal("0.5") - q.bid
    ask_gap = q.ask - Decimal("0.5")
    assert abs(bid_gap - ask_gap) <= Decimal("0.002")
    assert q.bid < q.ask


def test_positive_inventory_skews_reservation_down():
    pricer = StoikovPricer(_cfg())
    flat = pricer.compute_quotes(
        mid=Decimal("0.5"), inventory=Decimal("0"),
        sigma=Decimal("0.1"), ttl_hours=Decimal("5"),
    )
    long = pricer.compute_quotes(
        mid=Decimal("0.5"), inventory=Decimal("10"),
        sigma=Decimal("0.1"), ttl_hours=Decimal("5"),
    )
    assert long.reservation < flat.reservation
    assert long.ask <= flat.ask
    assert long.bid <= flat.bid


def test_negative_inventory_skews_reservation_up():
    pricer = StoikovPricer(_cfg())
    flat = pricer.compute_quotes(
        mid=Decimal("0.5"), inventory=Decimal("0"),
        sigma=Decimal("0.1"), ttl_hours=Decimal("5"),
    )
    short = pricer.compute_quotes(
        mid=Decimal("0.5"), inventory=Decimal("-10"),
        sigma=Decimal("0.1"), ttl_hours=Decimal("5"),
    )
    assert short.reservation > flat.reservation


def test_higher_sigma_widens_spread():
    # Use a high k so the fixed liquidity term is small and the inventory
    # term (which scales with sigma^2) dominates the half-spread.
    pricer = StoikovPricer(_cfg(
        k=Decimal("100"),
        max_spread=Decimal("1.0"),
    ))
    calm = pricer.compute_quotes(
        mid=Decimal("0.5"), inventory=Decimal("0"),
        sigma=Decimal("0.02"), ttl_hours=Decimal("1"),
    )
    wild = pricer.compute_quotes(
        mid=Decimal("0.5"), inventory=Decimal("0"),
        sigma=Decimal("0.2"), ttl_hours=Decimal("1"),
    )
    # Compare half_spread directly so probability-bound clipping doesn't mask it.
    assert wild.half_spread > calm.half_spread


def test_spread_respects_config_bounds():
    pricer = StoikovPricer(_cfg(min_spread=Decimal("0.05"), max_spread=Decimal("0.06")))
    q = pricer.compute_quotes(
        mid=Decimal("0.5"), inventory=Decimal("0"),
        sigma=Decimal("0.001"), ttl_hours=Decimal("0.01"),
    )
    # half_spread clipped => full spread inside [min, max] window
    assert q.spread >= Decimal("0.04")
    assert q.spread <= Decimal("0.08")


def test_quotes_rounded_to_tick():
    pricer = StoikovPricer(_cfg(tick_size=Decimal("0.001")))
    q = pricer.compute_quotes(
        mid=Decimal("0.5"), inventory=Decimal("0"),
        sigma=Decimal("0.05"), ttl_hours=Decimal("1"),
    )
    # Bid and ask are multiples of tick_size.
    assert (q.bid / Decimal("0.001")) == (q.bid / Decimal("0.001")).to_integral_value()
    assert (q.ask / Decimal("0.001")) == (q.ask / Decimal("0.001")).to_integral_value()


def test_quotes_inside_probability_range():
    pricer = StoikovPricer(_cfg(max_spread=Decimal("0.9")))
    q = pricer.compute_quotes(
        mid=Decimal("0.98"), inventory=Decimal("0"),
        sigma=Decimal("0.4"), ttl_hours=Decimal("100"),
    )
    assert Decimal("0") < q.bid < Decimal("1")
    assert Decimal("0") < q.ask < Decimal("1")
    assert q.bid < q.ask


def test_zero_mid_rejected():
    pricer = StoikovPricer(_cfg())
    with pytest.raises(ValueError):
        pricer.compute_quotes(
            mid=Decimal("0"), inventory=Decimal("0"),
            sigma=Decimal("0.05"),
        )


def test_negative_sigma_rejected():
    pricer = StoikovPricer(_cfg())
    with pytest.raises(ValueError):
        pricer.compute_quotes(
            mid=Decimal("0.5"), inventory=Decimal("0"),
            sigma=Decimal("-0.01"),
        )


def test_bid_below_ask_under_extreme_inventory():
    pricer = StoikovPricer(_cfg(max_spread=Decimal("0.5")))
    q = pricer.compute_quotes(
        mid=Decimal("0.5"), inventory=Decimal("500"),
        sigma=Decimal("0.3"), ttl_hours=Decimal("24"),
    )
    assert q.ask > q.bid
