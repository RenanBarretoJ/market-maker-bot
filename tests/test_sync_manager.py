"""Unit tests for the Supabase sync manager (offline + failure paths)."""
from __future__ import annotations

from pathlib import Path

import pytest

from database.sqlite_db import AsyncSQLiteDB
from database.sync_manager import SyncManager


class _FakeSupabase:
    """Minimal SupabaseClient stand-in."""

    def __init__(self, *, enabled: bool = True, fail: bool = False) -> None:
        self._enabled = enabled
        self._fail = fail
        self.trades_calls: list[list[dict]] = []
        self.events_calls: list[list[dict]] = []
        self.daily_calls: list[list[dict]] = []

    def is_enabled(self) -> bool:
        return self._enabled

    async def health_check(self) -> bool:
        return self._enabled

    async def upsert_trades(self, rows):
        if self._fail:
            return False
        self.trades_calls.append(rows)
        return True

    async def upsert_risk_events(self, rows):
        if self._fail:
            return False
        self.events_calls.append(rows)
        return True

    async def upsert_daily_pnl(self, rows):
        if self._fail:
            return False
        self.daily_calls.append(rows)
        return True


@pytest.fixture
async def db(tmp_path: Path) -> AsyncSQLiteDB:
    database = AsyncSQLiteDB(tmp_path / "sync_test.db")
    await database.init_db()
    yield database
    await database.close()


@pytest.mark.asyncio
async def test_unsynced_rows_are_picked_up_and_marked(db: AsyncSQLiteDB) -> None:
    tid = await db.insert_trade(
        market_id="BTC-15min", platform="polymarket",
        side="BID", price=0.5, size=10, fee=0.0, pnl=0.1,
    )
    fake = _FakeSupabase()
    sm = SyncManager(db, fake)
    await sm.force_sync()

    assert fake.trades_calls and len(fake.trades_calls[0]) == 1
    assert fake.trades_calls[0][0]["market_id"] == "BTC-15min"

    remaining = await db.get_unsynced_trades()
    assert remaining == []

    row = (await db.get_recent_trades(1))[0]
    assert row["id"] == tid
    assert row["synced"] == 1


@pytest.mark.asyncio
async def test_failed_upsert_leaves_rows_unsynced(db: AsyncSQLiteDB) -> None:
    await db.insert_trade(
        market_id="ETH-15min", platform="polymarket",
        side="ASK", price=0.6, size=5, fee=0.0, pnl=None,
    )
    fake = _FakeSupabase(fail=True)
    sm = SyncManager(db, fake)
    await sm.force_sync()

    pending = await db.get_unsynced_trades()
    assert len(pending) == 1
    # After failure, attempting again also doesn't raise.
    await sm.force_sync()


@pytest.mark.asyncio
async def test_offline_mode_never_raises(db: AsyncSQLiteDB) -> None:
    await db.insert_trade(
        market_id="BTC-15min", platform="polymarket",
        side="BID", price=0.4, size=10,
    )
    fake = _FakeSupabase(enabled=False)
    sm = SyncManager(db, fake)
    # Offline returns True from upsert stubs, so rows get marked synced.
    await sm.force_sync()


@pytest.mark.asyncio
async def test_risk_events_are_synced(db: AsyncSQLiteDB) -> None:
    eid = await db.insert_risk_event(
        event_type="kill_switch",
        reason="manual",
        details={"note": "test"},
    )
    fake = _FakeSupabase()
    sm = SyncManager(db, fake)
    await sm.force_sync()

    assert fake.events_calls and fake.events_calls[0][0]["event_type"] == "kill_switch"
    remaining = await db.get_unsynced_risk_events()
    assert remaining == []
    assert eid > 0
