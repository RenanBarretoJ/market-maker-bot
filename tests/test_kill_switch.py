"""Unit tests for the kill switch."""
from __future__ import annotations

import pytest

from bot.risk.kill_switch import KillSwitch


def _cfg(**overrides) -> dict:
    risk = {
        "max_daily_loss": -200.0,
        "max_total_exposure": 500.0,
        "max_per_market": 50.0,
        "max_latency_ms": 2000,
        "pre_expiry_pause_hours": 48,
        "news_pause_seconds": 60,
    }
    risk.update(overrides)
    return {"risk": risk}


def test_inactive_when_all_within_limits():
    ks = KillSwitch(_cfg())
    assert ks.check(daily_pnl=-10, total_exposure=100, latency_ms=200) is False
    assert ks.is_active is False


def test_daily_loss_breach_trips_check():
    ks = KillSwitch(_cfg())
    assert ks.check(daily_pnl=-200, total_exposure=0, latency_ms=100) is True
    assert ks.check(daily_pnl=-500, total_exposure=0, latency_ms=100) is True


def test_exposure_breach():
    ks = KillSwitch(_cfg())
    assert ks.check(daily_pnl=0, total_exposure=500, latency_ms=100) is True
    assert ks.check(daily_pnl=0, total_exposure=1000, latency_ms=100) is True


def test_latency_breach():
    ks = KillSwitch(_cfg())
    assert ks.check(daily_pnl=0, total_exposure=0, latency_ms=2000) is True


def test_latency_within_limits():
    ks = KillSwitch(_cfg())
    assert ks.check(daily_pnl=0, total_exposure=0, latency_ms=1999) is False


@pytest.mark.asyncio
async def test_trigger_sets_active_and_persists_reason():
    ks = KillSwitch(_cfg())
    await ks.trigger("manual", {"note": "test"})
    assert ks.is_active is True
    assert ks.reason == "manual"


@pytest.mark.asyncio
async def test_evaluate_trips_when_breached():
    ks = KillSwitch(_cfg())
    result = await ks.evaluate(daily_pnl=-500, total_exposure=0, latency_ms=100)
    assert result is True
    assert ks.is_active is True


def test_reset_restores_inactive_state():
    ks = KillSwitch(_cfg())
    ks.is_active = True
    ks.reason = "something"
    ks.reset()
    assert ks.is_active is False
    assert ks.reason == ""


def test_check_never_raises():
    """Even with nonsense input, check() must not raise — it swallows errors."""
    ks = KillSwitch(_cfg())
    # Passing something broken; the internal try/except must eat it.
    assert ks.check(daily_pnl=float("nan"), total_exposure=1, latency_ms=1) in (False, True)
