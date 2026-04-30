"""Tick-size guard tests."""
from __future__ import annotations

import math

import pytest

from bot.data.market_registry import MarketRegistry
from bot.execution.tick_size import (
    DEFAULT_TICK,
    PRICE_MAX,
    PRICE_MIN,
    clip_price,
    is_on_tick,
    round_to_tick,
)


# ── round_to_tick ────────────────────────────────────────────────────────────

def test_round_to_tick_default_is_one_cent():
    assert round_to_tick(0.5347) == pytest.approx(0.53)
    assert round_to_tick(0.5350) == pytest.approx(0.54)  # banker's: .5 → even
    assert round_to_tick(0.5450) == pytest.approx(0.54)  # banker's: .5 → even


def test_round_to_tick_one_tenth_cent():
    assert round_to_tick(0.5347, tick=0.001) == pytest.approx(0.535)
    assert round_to_tick(0.0123, tick=0.001) == pytest.approx(0.012)


def test_round_to_tick_clips_to_price_range():
    assert round_to_tick(0.0001) == PRICE_MIN
    assert round_to_tick(0.999999) == PRICE_MAX
    assert round_to_tick(1.5) == PRICE_MAX


def test_round_to_tick_preserves_already_on_tick():
    assert round_to_tick(0.50) == pytest.approx(0.50)
    assert round_to_tick(0.07, tick=0.01) == pytest.approx(0.07)


def test_round_to_tick_invalid_tick_raises():
    with pytest.raises(ValueError):
        round_to_tick(0.5, tick=0)
    with pytest.raises(ValueError):
        round_to_tick(0.5, tick=-0.01)


def test_round_to_tick_rejects_nan_inf():
    with pytest.raises(ValueError):
        round_to_tick(float("nan"))
    with pytest.raises(ValueError):
        round_to_tick(float("inf"))


# ── is_on_tick ──────────────────────────────────────────────────────────────

def test_is_on_tick_true_for_exact():
    assert is_on_tick(0.50) is True
    assert is_on_tick(0.07, tick=0.01) is True
    assert is_on_tick(0.123, tick=0.001) is True


def test_is_on_tick_false_for_off_grid():
    assert is_on_tick(0.5347) is False
    assert is_on_tick(0.5347, tick=0.001) is False


# ── clip_price ──────────────────────────────────────────────────────────────

def test_clip_price_within_range_passthrough():
    assert clip_price(0.5) == 0.5


def test_clip_price_clamps_low_high():
    assert clip_price(0.001) == PRICE_MIN
    assert clip_price(0.999) == PRICE_MAX


def test_clip_price_rejects_nan():
    with pytest.raises(ValueError):
        clip_price(float("nan"))


# ── MarketRegistry.get_tick_size ────────────────────────────────────────────

def test_registry_default_tick_when_unspecified():
    cfg = {"platforms": {"polymarket": {"enabled": True, "markets": [
        {"id": "m1", "category": "test"}
    ]}}}
    reg = MarketRegistry(cfg)
    assert reg.get_tick_size("m1") == DEFAULT_TICK


def test_registry_per_market_override():
    cfg = {"platforms": {"polymarket": {"enabled": True, "markets": [
        {"id": "m1", "tick_size": 0.001},
    ]}}}
    reg = MarketRegistry(cfg)
    assert reg.get_tick_size("m1") == pytest.approx(0.001)


def test_registry_unknown_market_returns_default():
    reg = MarketRegistry({"platforms": {}})
    assert reg.get_tick_size("nope") == DEFAULT_TICK


def test_registry_invalid_override_falls_back_to_default():
    cfg = {"platforms": {"polymarket": {"enabled": True, "markets": [
        {"id": "m1", "tick_size": "garbage"},
        {"id": "m2", "tick_size": 0},
        {"id": "m3", "tick_size": -0.01},
    ]}}}
    reg = MarketRegistry(cfg)
    assert reg.get_tick_size("m1") == DEFAULT_TICK
    assert reg.get_tick_size("m2") == DEFAULT_TICK
    assert reg.get_tick_size("m3") == DEFAULT_TICK
