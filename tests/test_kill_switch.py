"""Unit tests for the kill switch risk module."""
from __future__ import annotations

from decimal import Decimal

import pytest

from bot.config import RiskConfig
from bot.risk.kill_switch import KillSwitch


def _cfg(**overrides) -> RiskConfig:
    base = dict(
        daily_loss_limit=Decimal("-50"),
        max_drawdown=Decimal("-100"),
        max_inventory_usd=Decimal("500"),
        max_latency_ms=2000,
        cooldown_seconds=60,
    )
    base.update(overrides)
    return RiskConfig(**base)


def test_ok_within_all_limits():
    ks = KillSwitch(_cfg())
    result = ks.check(
        realized_pnl=Decimal("10"),
        inventory_usd=Decimal("100"),
        latency_ms=200,
    )
    assert result.ok is True
    assert not result.breached
    assert not ks.tripped


def test_daily_loss_limit_breach():
    ks = KillSwitch(_cfg())
    result = ks.check(
        realized_pnl=Decimal("-50"),
        inventory_usd=Decimal("0"),
        latency_ms=100,
    )
    assert not result.ok
    assert "daily_loss" in result.breached


def test_drawdown_breach_after_peak():
    ks = KillSwitch(_cfg(max_drawdown=Decimal("-20")))
    ks.update_peak(Decimal("50"))
    result = ks.check(
        realized_pnl=Decimal("25"),  # drawdown = -25, below -20 limit
        inventory_usd=Decimal("0"),
        latency_ms=100,
    )
    assert not result.ok
    assert "drawdown" in result.breached


def test_inventory_breach_positive_side():
    ks = KillSwitch(_cfg())
    result = ks.check(
        realized_pnl=Decimal("0"),
        inventory_usd=Decimal("500"),
        latency_ms=100,
    )
    assert "inventory" in result.breached


def test_inventory_breach_negative_side():
    ks = KillSwitch(_cfg())
    result = ks.check(
        realized_pnl=Decimal("0"),
        inventory_usd=Decimal("-600"),
        latency_ms=100,
    )
    assert "inventory" in result.breached


def test_latency_breach():
    ks = KillSwitch(_cfg())
    result = ks.check(
        realized_pnl=Decimal("0"),
        inventory_usd=Decimal("0"),
        latency_ms=5000,
    )
    assert "latency" in result.breached


def test_multiple_breaches_reported():
    ks = KillSwitch(_cfg())
    result = ks.check(
        realized_pnl=Decimal("-100"),
        inventory_usd=Decimal("-700"),
        latency_ms=5000,
    )
    assert set(result.breached) >= {"daily_loss", "inventory", "latency"}


@pytest.mark.asyncio
async def test_evaluate_trips_switch():
    ks = KillSwitch(_cfg())
    assert not ks.tripped
    await ks.evaluate(
        realized_pnl=Decimal("-60"),
        inventory_usd=Decimal("0"),
        latency_ms=100,
    )
    assert ks.tripped
    assert "daily_loss" in ks.reasons


@pytest.mark.asyncio
async def test_tripped_switch_stays_tripped_in_cooldown():
    ks = KillSwitch(_cfg())
    await ks.evaluate(
        realized_pnl=Decimal("-60"),
        inventory_usd=Decimal("0"),
        latency_ms=100,
    )
    result = await ks.evaluate(
        realized_pnl=Decimal("0"),  # healthy
        inventory_usd=Decimal("0"),
        latency_ms=100,
    )
    assert not result.ok
    assert ks.tripped


def test_manual_reset():
    ks = KillSwitch(_cfg())
    ks._tripped = True
    ks._reasons = ["daily_loss"]
    ks.reset()
    assert not ks.tripped
    assert ks.reasons == []
