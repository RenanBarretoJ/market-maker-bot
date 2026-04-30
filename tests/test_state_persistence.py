"""State persistence tests (P0.4)."""
from __future__ import annotations

from pathlib import Path

import pytest

from bot.execution.position_tracker import PositionTracker
from bot.risk.kill_switch import KillSwitch
from database.sqlite_db import AsyncSQLiteDB


@pytest.fixture
async def db(tmp_path: Path):
    d = AsyncSQLiteDB(path=tmp_path / "state.db")
    await d.init_db()
    yield d
    await d.close()


# ── PositionTracker.load_from_db ────────────────────────────────────────────

async def test_position_tracker_rehydrates_from_trades(db):
    # seed: 2 fills for one market — buy 10 @ 0.40, sell 6 @ 0.50.
    await db.insert_trade(
        market_id="m1", platform="polymarket",
        side="BID", price=0.40, size=10, fee=0.0, pnl=None,
    )
    await db.insert_trade(
        market_id="m1", platform="polymarket",
        side="ASK", price=0.50, size=6, fee=0.0, pnl=None,
    )
    pt = PositionTracker()
    n = await pt.load_from_db(db)
    assert n == 2
    snap = pt.snapshot()
    assert "m1" in snap
    led = snap["m1"]
    # 10 long @ 0.40, then sell 6 @ 0.50 => realize +0.60, inventory 4 @ 0.40
    assert abs(led["inventory"] - 4.0) < 1e-9
    assert abs(led["realized_pnl"] - 0.6) < 1e-9


async def test_position_tracker_load_is_idempotent(db):
    await db.insert_trade(
        market_id="m1", platform="polymarket",
        side="BID", price=0.40, size=10, fee=0.0, pnl=None,
    )
    pt = PositionTracker()
    await pt.load_from_db(db)
    snap_a = pt.snapshot()
    await pt.load_from_db(db)
    snap_b = pt.snapshot()
    assert snap_a == snap_b


# ── KillSwitch.load latch ───────────────────────────────────────────────────

def _cfg():
    return {
        "risk": {
            "max_daily_loss": -200.0,
            "max_total_exposure": 500.0,
            "max_latency_ms": 2000.0,
        }
    }


async def test_kill_switch_latch_persists_across_restart(db):
    ks = KillSwitch(_cfg(), db=db)
    await ks.trigger("daily_loss=-500", {"daily_pnl": -500})
    assert ks.is_active is True

    # Simulate a restart: brand-new instance, must reload the latch.
    ks2 = KillSwitch(_cfg(), db=db)
    assert ks2.is_active is False  # before load
    await ks2.load()
    assert ks2.is_active is True
    assert "daily_loss" in ks2.reason


async def test_kill_switch_load_is_noop_when_no_latch(db):
    ks = KillSwitch(_cfg(), db=db)
    await ks.load()
    assert ks.is_active is False


async def test_kill_switch_load_handles_corrupt_payload(db):
    await db.state_set("kill_switch", "not-json{{")
    ks = KillSwitch(_cfg(), db=db)
    await ks.load()
    # Corrupt latch should NOT trip the switch — the safer default is "not active".
    assert ks.is_active is False


# ── bot_state key/value ─────────────────────────────────────────────────────

async def test_state_set_get_roundtrip(db):
    assert await db.state_get("k") is None
    await db.state_set("k", "v1")
    assert await db.state_get("k") == "v1"
    await db.state_set("k", "v2")
    assert await db.state_get("k") == "v2"


async def test_state_delete(db):
    await db.state_set("k", "v")
    await db.state_delete("k")
    assert await db.state_get("k") is None
