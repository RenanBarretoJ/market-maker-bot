"""Unit tests for MarkoutRecorder + markouts schema."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from bot.analysis.markout_recorder import MarkoutRecorder
from database.sqlite_db import AsyncSQLiteDB


@pytest.fixture
async def db(tmp_path: Path) -> AsyncSQLiteDB:
    database = AsyncSQLiteDB(tmp_path / "markout_test.db")
    await database.init_db()
    yield database
    await database.close()


async def _backdate_trade(db: AsyncSQLiteDB, trade_id: int, seconds_ago: int) -> None:
    conn = db._require()
    ts = (datetime.utcnow() - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%d %H:%M:%S")
    await conn.execute("UPDATE trades SET executed_at = ? WHERE id = ?", (ts, trade_id))
    await conn.commit()


@pytest.mark.asyncio
async def test_bid_fill_gets_positive_markout_when_price_rises(db: AsyncSQLiteDB) -> None:
    # Fill: we bought at 0.48 with mid 0.50 at the time.
    trade_id = await db.insert_trade(
        market_id="BTC-15min-up", platform="polymarket",
        side="BID", price=0.48, size=10.0, fill_mid=0.50,
    )
    # Backdate so the 30s horizon has already elapsed.
    await _backdate_trade(db, trade_id, seconds_ago=35)
    # Current mid moved up to 0.55.
    await db.update_market_state("BTC-15min-up", "polymarket",
                                  bid=0.54, ask=0.56, mid=0.55)

    recorder = MarkoutRecorder(db, horizons=[30])
    n = await recorder.scan_once()
    assert n == 1

    summary = await db.markout_summary("BTC-15min-up")
    assert len(summary) == 1
    row = summary[0]
    # BID: markout = mid_now - fill_price = 0.55 - 0.48 = 0.07
    assert row["avg_markout"] == pytest.approx(0.07, abs=1e-6)
    # PnL = 0.07 * 10 = 0.70
    assert row["total_pnl"] == pytest.approx(0.70, abs=1e-6)
    # Drift = mid_now - fill_mid = 0.55 - 0.50 = 0.05 (favorable for BID)
    assert row["avg_drift"] == pytest.approx(0.05, abs=1e-6)
    assert row["hit_rate"] == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_bid_filled_right_before_drop_is_toxic(db: AsyncSQLiteDB) -> None:
    """Classic adverse selection: we bought, then the market immediately dropped."""
    trade_id = await db.insert_trade(
        market_id="ETH-15min-up", platform="polymarket",
        side="BID", price=0.50, size=10.0, fill_mid=0.50,
    )
    await _backdate_trade(db, trade_id, seconds_ago=35)
    # Mid dropped to 0.45 — we got picked off.
    await db.update_market_state("ETH-15min-up", "polymarket",
                                  bid=0.44, ask=0.46, mid=0.45)

    recorder = MarkoutRecorder(db, horizons=[30])
    await recorder.scan_once()

    summary = await db.markout_summary("ETH-15min-up")
    row = summary[0]
    # markout = 0.45 - 0.50 = -0.05 (bad)
    assert row["avg_markout"] == pytest.approx(-0.05, abs=1e-6)
    assert row["total_pnl"] == pytest.approx(-0.50, abs=1e-6)
    assert row["hit_rate"] == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_ask_fill_sign_convention(db: AsyncSQLiteDB) -> None:
    """ASK = we sold; positive markout means mid dropped after our sell."""
    trade_id = await db.insert_trade(
        market_id="BTC-15min-up", platform="polymarket",
        side="ASK", price=0.52, size=10.0, fill_mid=0.50,
    )
    await _backdate_trade(db, trade_id, seconds_ago=35)
    await db.update_market_state("BTC-15min-up", "polymarket",
                                  bid=0.46, ask=0.48, mid=0.47)

    recorder = MarkoutRecorder(db, horizons=[30])
    await recorder.scan_once()

    summary = await db.markout_summary("BTC-15min-up")
    row = summary[0]
    # ASK markout = fill_price - mid_now = 0.52 - 0.47 = 0.05 (good)
    assert row["avg_markout"] == pytest.approx(0.05, abs=1e-6)
    # Drift (side-adjusted for ASK) = fill_mid - mid_now = 0.50 - 0.47 = 0.03
    assert row["avg_drift"] == pytest.approx(0.03, abs=1e-6)


@pytest.mark.asyncio
async def test_markout_not_computed_if_horizon_hasnt_elapsed(db: AsyncSQLiteDB) -> None:
    await db.insert_trade(
        market_id="BTC-15min-up", platform="polymarket",
        side="BID", price=0.48, size=10.0, fill_mid=0.50,
    )
    # Don't backdate — trade is fresh; 30s hasn't passed.
    await db.update_market_state("BTC-15min-up", "polymarket",
                                  bid=0.49, ask=0.51, mid=0.50)

    recorder = MarkoutRecorder(db, horizons=[30])
    n = await recorder.scan_once()
    assert n == 0
    summary = await db.markout_summary("BTC-15min-up")
    assert summary == []


@pytest.mark.asyncio
async def test_idempotent_computation(db: AsyncSQLiteDB) -> None:
    """Re-running the recorder should not duplicate markouts."""
    trade_id = await db.insert_trade(
        market_id="BTC-15min-up", platform="polymarket",
        side="BID", price=0.48, size=10.0, fill_mid=0.50,
    )
    await _backdate_trade(db, trade_id, seconds_ago=35)
    await db.update_market_state("BTC-15min-up", "polymarket",
                                  bid=0.54, ask=0.56, mid=0.55)

    recorder = MarkoutRecorder(db, horizons=[30])
    n1 = await recorder.scan_once()
    n2 = await recorder.scan_once()
    assert n1 == 1
    assert n2 == 0  # already computed

    summary = await db.markout_summary()
    assert len(summary) == 1
    assert int(summary[0]["n"]) == 1


@pytest.mark.asyncio
async def test_multiple_horizons(db: AsyncSQLiteDB) -> None:
    trade_id = await db.insert_trade(
        market_id="BTC-15min-up", platform="polymarket",
        side="BID", price=0.48, size=10.0, fill_mid=0.50,
    )
    await _backdate_trade(db, trade_id, seconds_ago=400)  # older than 5min
    await db.update_market_state("BTC-15min-up", "polymarket",
                                  bid=0.54, ask=0.56, mid=0.55)

    recorder = MarkoutRecorder(db, horizons=[30, 60, 300])
    await recorder.scan_once()

    summary = await db.markout_summary()
    horizons = sorted(int(r["horizon_seconds"]) for r in summary)
    assert horizons == [30, 60, 300]
