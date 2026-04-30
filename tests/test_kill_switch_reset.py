"""Manual reset policy + CLI."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from bot.risk.kill_switch import KillSwitch, _STATE_KEY
from database.sqlite_db import AsyncSQLiteDB


def _cfg() -> dict:
    return {"risk": {
        "max_daily_loss": -200.0,
        "max_total_exposure": 500.0,
        "max_latency_ms": 2000.0,
    }}


@pytest.fixture
async def db(tmp_path: Path):
    d = AsyncSQLiteDB(path=tmp_path / "ksr.db")
    await d.init_db()
    yield d
    await d.close()


# ── async_reset clears persisted latch ──────────────────────────────────────

async def test_async_reset_clears_persisted_latch(db):
    ks = KillSwitch(_cfg(), db=db)
    await ks.trigger("max_daily_loss=-300", {"daily_pnl": -300})
    assert ks.is_active is True

    raw_before = await db.state_get(_STATE_KEY)
    assert raw_before is not None
    data_before = json.loads(raw_before)
    assert data_before["active"] is True

    await ks.async_reset()
    assert ks.is_active is False
    assert ks.reason == ""

    raw_after = await db.state_get(_STATE_KEY)
    data_after = json.loads(raw_after)
    assert data_after["active"] is False
    assert "reset_at" in data_after


async def test_async_reset_then_load_does_not_reactivate(db):
    ks = KillSwitch(_cfg(), db=db)
    await ks.trigger("test", {"daily_pnl": -300})
    await ks.async_reset()

    ks2 = KillSwitch(_cfg(), db=db)
    await ks2.load()
    assert ks2.is_active is False


# ── sync reset() does NOT clear persisted state ─────────────────────────────

async def test_sync_reset_only_clears_memory(db):
    """Sync reset is for tests/legacy callers; persisted latch survives."""
    ks = KillSwitch(_cfg(), db=db)
    await ks.trigger("test", {"daily_pnl": -300})
    ks.reset()
    assert ks.is_active is False

    # The persisted record is still active=True — a restart would re-latch.
    ks2 = KillSwitch(_cfg(), db=db)
    await ks2.load()
    assert ks2.is_active is True


# ── CLI script ──────────────────────────────────────────────────────────────

async def test_cli_dry_run_does_not_clear(tmp_path, monkeypatch):
    """Without --force, the script reports but does not clear."""
    db_path = tmp_path / "cli.db"
    d = AsyncSQLiteDB(path=db_path)
    await d.init_db()
    ks = KillSwitch(_cfg(), db=d)
    await ks.trigger("test", {"daily_pnl": -300})
    await d.close()

    # Point the script at our db by monkeypatching CONFIG.database.sqlite_path
    # via env. Simplest approach: invoke as a subprocess with a wrapper
    # importing bot.config and overriding before sqlite_path() is called.
    import bot.config as cfg
    monkeypatch.setitem(cfg.CONFIG["database"], "sqlite_path", str(db_path))

    project_root = Path(__file__).resolve().parent.parent
    script = project_root / "scripts" / "kill_switch_reset.py"
    env = {
        **__import__("os").environ,
        "PYTHONPATH": str(project_root),
    }
    result = subprocess.run(
        [sys.executable, str(script), "--db", str(db_path)],
        capture_output=True, text=True, env=env, timeout=30,
    )
    assert result.returncode == 1, f"stdout={result.stdout!r}"
    assert "Use --force" in result.stdout

    # latch still active
    d2 = AsyncSQLiteDB(path=db_path)
    await d2.init_db()
    raw = await d2.state_get(_STATE_KEY)
    await d2.close()
    assert raw is not None
    assert json.loads(raw)["active"] is True


async def test_cli_force_clears_latch(tmp_path, monkeypatch):
    db_path = tmp_path / "cli2.db"
    d = AsyncSQLiteDB(path=db_path)
    await d.init_db()
    ks = KillSwitch(_cfg(), db=d)
    await ks.trigger("test_reason", {"daily_pnl": -300})
    await d.close()

    import bot.config as cfg
    monkeypatch.setitem(cfg.CONFIG["database"], "sqlite_path", str(db_path))

    project_root = Path(__file__).resolve().parent.parent
    script = project_root / "scripts" / "kill_switch_reset.py"
    env = {
        **__import__("os").environ,
        "PYTHONPATH": str(project_root),
    }
    result = subprocess.run(
        [
            sys.executable, str(script),
            "--db", str(db_path),
            "--force", "--reason", "ops_test",
        ],
        capture_output=True, text=True, env=env, timeout=30,
    )
    assert result.returncode == 0, f"stdout={result.stdout!r}"
    assert "CLEARED" in result.stdout

    d2 = AsyncSQLiteDB(path=db_path)
    await d2.init_db()
    raw = await d2.state_get(_STATE_KEY)
    await d2.close()
    assert raw is not None
    data = json.loads(raw)
    assert data["active"] is False
    assert data["previous_reason"] == "test_reason"
    assert data["reset_reason"] == "ops_test"
