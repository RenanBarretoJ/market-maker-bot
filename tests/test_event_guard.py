"""Unit tests for the EventGuard."""
from __future__ import annotations

import time

import pytest

from bot.data.market_registry import MarketRegistry
from bot.risk.event_guard import EventGuard


def _registry() -> MarketRegistry:
    return MarketRegistry({
        "platforms": {
            "polymarket": {
                "enabled": True,
                "markets": [
                    {"id": "BTC-15min", "category": "btc_15min"},
                    {"id": "LONG-DAILY", "category": "daily"},
                ],
            },
        },
    })


def test_not_paused_by_default():
    guard = EventGuard(_registry())
    assert guard.is_paused("BTC-15min") is False


def test_pause_market_expires():
    guard = EventGuard(_registry())
    guard.pause_market("BTC-15min", seconds=0.05, reason="test")
    assert guard.is_paused("BTC-15min") is True
    time.sleep(0.08)
    assert guard.is_paused("BTC-15min") is False


def test_pause_all_blocks_every_market():
    guard = EventGuard(_registry())
    guard.pause_all(seconds=0.05, reason="news")
    assert guard.is_paused("BTC-15min") is True
    assert guard.is_paused("LONG-DAILY") is True
    time.sleep(0.08)
    assert guard.is_paused("BTC-15min") is False


def test_pre_expiry_doubles_spread():
    guard = EventGuard(_registry())
    # BTC-15min has ttl=0.25h, pre_expiry threshold=48h
    multiplier = guard.get_spread_multiplier("BTC-15min")
    assert multiplier == pytest.approx(2.0)


def test_long_dated_market_has_base_multiplier():
    # daily = 24h TTL, still under 48h threshold per spec
    guard = EventGuard(_registry())
    assert guard.get_spread_multiplier("LONG-DAILY") == pytest.approx(2.0)


def test_macro_blackout_triples_spread():
    """Macro calendar signaling blackout => 3.0x overrides pre-expiry."""
    class _Macro:
        def is_blackout_day(self, category):  # noqa: D401
            return True
    guard = EventGuard(_registry(), macro_calendar=_Macro())
    assert guard.get_spread_multiplier("BTC-15min") == pytest.approx(3.0)


def test_resume_all_clears_pauses():
    guard = EventGuard(_registry())
    guard.pause_market("BTC-15min", seconds=5)
    guard.pause_all(seconds=5)
    guard.resume_all()
    assert guard.is_paused("BTC-15min") is False
    assert guard.is_paused("LONG-DAILY") is False
