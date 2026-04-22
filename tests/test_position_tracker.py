"""Unit tests for PositionTracker (round-trip PnL + exposure)."""
from __future__ import annotations

import pytest

from bot.execution.position_tracker import PositionTracker


def test_zero_pnl_without_fills():
    pt = PositionTracker()
    assert pt.get_realized_pnl("BTC-15min") == 0.0
    assert pt.get_unrealized_pnl("BTC-15min", 0.5) == 0.0
    assert pt.get_total_exposure() == 0.0


def test_round_trip_pnl_long():
    """Buy 10 @ 0.48, sell 10 @ 0.52 -> +$0.40 before fees."""
    pt = PositionTracker()
    pt.update_fill("BTC-15min", "BID", price=0.48, size=10)
    pt.update_fill("BTC-15min", "ASK", price=0.52, size=10)
    assert pt.get_realized_pnl("BTC-15min") == pytest.approx(0.40, abs=1e-9)
    assert pt.get_inventory("BTC-15min") == 0.0


def test_round_trip_pnl_short():
    """Sell 10 @ 0.55, buy back 10 @ 0.50 -> +$0.50."""
    pt = PositionTracker()
    pt.update_fill("BTC-15min", "ASK", price=0.55, size=10)
    pt.update_fill("BTC-15min", "BID", price=0.50, size=10)
    assert pt.get_realized_pnl("BTC-15min") == pytest.approx(0.50, abs=1e-9)
    assert pt.get_inventory("BTC-15min") == 0.0


def test_partial_close_books_partial_pnl():
    pt = PositionTracker()
    pt.update_fill("BTC-15min", "BID", price=0.40, size=20)
    pt.update_fill("BTC-15min", "ASK", price=0.50, size=10)
    # Closed 10 at +$0.10 each = $1.00 realized; 10 still long
    assert pt.get_realized_pnl("BTC-15min") == pytest.approx(1.00, abs=1e-9)
    assert pt.get_inventory("BTC-15min") == 10.0


def test_fees_are_deducted():
    pt = PositionTracker()
    pt.update_fill("BTC-15min", "BID", 0.50, 10, fee=0.1)
    pt.update_fill("BTC-15min", "ASK", 0.55, 10, fee=0.1)
    # Gross +$0.50 minus $0.20 fees = +$0.30
    assert pt.get_realized_pnl("BTC-15min") == pytest.approx(0.30, abs=1e-9)


def test_unrealized_pnl_long():
    pt = PositionTracker()
    pt.update_fill("BTC-15min", "BID", 0.40, 10)
    # Mark at 0.50 -> (0.50-0.40)*10 = 1.0
    assert pt.get_unrealized_pnl("BTC-15min", 0.50) == pytest.approx(1.0, abs=1e-9)


def test_unrealized_pnl_short():
    pt = PositionTracker()
    pt.update_fill("BTC-15min", "ASK", 0.60, 10)
    # Mark at 0.50 -> (0.60-0.50)*10 = 1.0
    assert pt.get_unrealized_pnl("BTC-15min", 0.50) == pytest.approx(1.0, abs=1e-9)


def test_total_exposure_uses_last_mid():
    pt = PositionTracker()
    pt.update_fill("BTC-15min", "BID", 0.40, 10)
    pt.update_fill("ETH-15min", "ASK", 0.60, 5)
    pt.update_mid("BTC-15min", 0.50)
    pt.update_mid("ETH-15min", 0.55)
    # 10 * 0.50 + 5 * 0.55 = 5.0 + 2.75 = 7.75
    assert pt.get_total_exposure() == pytest.approx(7.75, abs=1e-9)


def test_average_price_updates_on_subsequent_buys():
    pt = PositionTracker()
    pt.update_fill("BTC-15min", "BID", 0.40, 10)
    pt.update_fill("BTC-15min", "BID", 0.60, 10)
    # Selling all at 0.55 -> (0.55 - 0.50) * 20 = 1.00
    pt.update_fill("BTC-15min", "ASK", 0.55, 20)
    assert pt.get_realized_pnl("BTC-15min") == pytest.approx(1.00, abs=1e-9)
