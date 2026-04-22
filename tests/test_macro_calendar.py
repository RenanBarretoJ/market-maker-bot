"""Unit tests for MacroCalendar."""
from __future__ import annotations

from datetime import date, timedelta

from bot.risk import macro_calendar as macro_module
from bot.risk.macro_calendar import MacroCalendar


def test_blackout_returns_false_when_disabled():
    cal = MacroCalendar({"enabled": False})
    assert cal.is_blackout_day("fed_markets") is False


def test_blackout_on_fomc_day(monkeypatch):
    fake_today = date(2026, 3, 19)  # one of the FOMC dates
    monkeypatch.setattr(macro_module, "date",
                        type("D", (), {"today": staticmethod(lambda: fake_today)}))
    cal = MacroCalendar({"enabled": True})
    assert cal.is_blackout_day("fed_markets") is True


def test_blackout_day_before_fomc(monkeypatch):
    fake_today = date(2026, 3, 18)
    monkeypatch.setattr(macro_module, "date",
                        type("D", (), {"today": staticmethod(lambda: fake_today)}))
    cal = MacroCalendar({"enabled": True})
    assert cal.is_blackout_day("fed_markets") is True


def test_unrelated_category_unaffected(monkeypatch):
    fake_today = date(2026, 3, 19)
    monkeypatch.setattr(macro_module, "date",
                        type("D", (), {"today": staticmethod(lambda: fake_today)}))
    cal = MacroCalendar({"enabled": True})
    assert cal.is_blackout_day("btc_15min") is False


def test_hours_to_next_event_is_finite_for_fed():
    cal = MacroCalendar({"enabled": True})
    hrs = cal.hours_to_next_event("fed_markets")
    assert hrs >= 0.0
    assert hrs != float("inf")


def test_hours_to_next_event_is_inf_for_unknown():
    cal = MacroCalendar({"enabled": True})
    assert cal.hours_to_next_event("whatever") == float("inf")


def test_next_event_description_for_fed():
    cal = MacroCalendar({"enabled": True})
    desc = cal.get_next_event_description("fed_markets")
    assert "FOMC" in desc
