"""Triple-lock LIVE mode tests (P0.1).

Lacres exigidos: yaml.bot.mode, BOT_EXECUTION_MODE env, data/LIVE_ENABLED
file, BOT_LIVE_ACK env. Faltando QUALQUER um => dry_run.
"""
from __future__ import annotations

import importlib

import pytest

import bot.config as cfg


@pytest.fixture
def live_env(monkeypatch, tmp_path):
    """Arm all four locks (yaml, env, flag-file, ack)."""
    monkeypatch.setitem(cfg.CONFIG["bot"], "mode", "live")
    monkeypatch.setenv(cfg.EXECUTION_MODE_ENV, "live")
    monkeypatch.setenv(cfg.LIVE_ACK_ENV, cfg.REQUIRED_LIVE_ACK)
    flag = tmp_path / "LIVE_ENABLED"
    flag.write_text("ok")
    monkeypatch.setattr(cfg, "LIVE_ENABLED_FLAG", flag)
    yield
    # leave config dict back to dry_run for safety
    cfg.CONFIG["bot"]["mode"] = "dry_run"


def test_dry_run_default_when_yaml_says_dry(monkeypatch):
    monkeypatch.setitem(cfg.CONFIG["bot"], "mode", "dry_run")
    assert cfg.is_live_mode() is False
    assert cfg.is_dry_run() is True
    assert cfg.mode() == "dry_run"


def test_live_blocked_without_env(monkeypatch, tmp_path):
    monkeypatch.setitem(cfg.CONFIG["bot"], "mode", "live")
    monkeypatch.delenv(cfg.EXECUTION_MODE_ENV, raising=False)
    monkeypatch.setenv(cfg.LIVE_ACK_ENV, cfg.REQUIRED_LIVE_ACK)
    flag = tmp_path / "LIVE_ENABLED"
    flag.write_text("x")
    monkeypatch.setattr(cfg, "LIVE_ENABLED_FLAG", flag)
    assert cfg.is_live_mode() is False
    cfg.CONFIG["bot"]["mode"] = "dry_run"


def test_live_blocked_without_flag_file(monkeypatch, tmp_path):
    monkeypatch.setitem(cfg.CONFIG["bot"], "mode", "live")
    monkeypatch.setenv(cfg.EXECUTION_MODE_ENV, "live")
    monkeypatch.setenv(cfg.LIVE_ACK_ENV, cfg.REQUIRED_LIVE_ACK)
    # flag does NOT exist
    monkeypatch.setattr(cfg, "LIVE_ENABLED_FLAG", tmp_path / "MISSING")
    assert cfg.is_live_mode() is False
    cfg.CONFIG["bot"]["mode"] = "dry_run"


def test_live_blocked_without_ack(monkeypatch, tmp_path):
    monkeypatch.setitem(cfg.CONFIG["bot"], "mode", "live")
    monkeypatch.setenv(cfg.EXECUTION_MODE_ENV, "live")
    monkeypatch.setenv(cfg.LIVE_ACK_ENV, "wrong_ack")
    flag = tmp_path / "LIVE_ENABLED"
    flag.write_text("x")
    monkeypatch.setattr(cfg, "LIVE_ENABLED_FLAG", flag)
    assert cfg.is_live_mode() is False
    cfg.CONFIG["bot"]["mode"] = "dry_run"


def test_live_when_all_four_armed(live_env):
    assert cfg.is_live_mode() is True
    assert cfg.mode() == "live"


def test_diagnostic_lists_missing_lacres(monkeypatch):
    monkeypatch.setitem(cfg.CONFIG["bot"], "mode", "dry_run")
    monkeypatch.delenv(cfg.EXECUTION_MODE_ENV, raising=False)
    monkeypatch.delenv(cfg.LIVE_ACK_ENV, raising=False)
    diag = cfg.mode_diagnostic()
    assert diag["effective"] == "dry_run"
    assert "yaml" in diag["missing"]
    assert "env" in diag["missing"]
    assert "ack" in diag["missing"]


def test_validate_config_rejects_negative_gamma():
    bad = {
        "bot": {"mode": "dry_run"},
        "risk": {"max_daily_loss": -200, "max_total_exposure": 500},
        "pricing": {"gamma": 0, "kappa": 80, "min_edge": 0.02},
    }
    with pytest.raises(ValueError, match="gamma"):
        cfg._validate_config(bad)


def test_validate_config_rejects_positive_max_daily_loss():
    bad = {
        "bot": {"mode": "dry_run"},
        "risk": {"max_daily_loss": 200, "max_total_exposure": 500},
        "pricing": {"gamma": 0.2, "kappa": 80, "min_edge": 0.02},
    }
    with pytest.raises(ValueError, match="max_daily_loss"):
        cfg._validate_config(bad)


def test_validate_config_rejects_invalid_mode():
    bad = {
        "bot": {"mode": "liv"},   # typo
        "risk": {"max_daily_loss": -200, "max_total_exposure": 500},
        "pricing": {"gamma": 0.2, "kappa": 80, "min_edge": 0.02},
    }
    with pytest.raises(ValueError, match="bot.mode"):
        cfg._validate_config(bad)


def test_mask_secret_short_input_fully_masked():
    assert cfg.mask_secret("abc") == "***"
    assert cfg.mask_secret("") == ""


def test_mask_secret_long_input_partial():
    out = cfg.mask_secret("0123456789abcdefghij")
    assert out.startswith("0123")
    assert out.endswith("ghij")
    assert "…" in out
