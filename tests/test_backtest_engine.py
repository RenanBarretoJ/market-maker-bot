"""Unit tests for the Phase 5 backtesting engine + optimizer."""
from __future__ import annotations

from pathlib import Path

import pytest

from backtesting.backtest_engine import BacktestEngine
from backtesting.param_optimizer import ParamOptimizer
from database.sqlite_db import AsyncSQLiteDB


@pytest.fixture
async def db(tmp_path: Path) -> AsyncSQLiteDB:
    database = AsyncSQLiteDB(tmp_path / "bt_test.db")
    await database.init_db()
    # Seed some fake tick history so the engine has something to chew on.
    for i in range(200):
        price = 0.50 + 0.05 * ((i % 20) - 10) / 10.0
        side = "BID" if i % 2 == 0 else "ASK"
        await database.insert_trade(
            market_id="BTC-15min-up",
            platform="polymarket",
            side=side, price=price, size=10, fee=0.0, pnl=0.1,
        )
    yield database
    await database.close()


@pytest.mark.asyncio
async def test_backtest_returns_populated_result(db: AsyncSQLiteDB) -> None:
    engine = BacktestEngine(db)
    result = await engine.run(
        market_id="BTC-15min-up",
        gamma=0.1, kappa=1.5, min_edge=0.02,
    )
    assert result.market_id == "BTC-15min-up"
    assert result.num_trades > 0
    assert result.fill_rate >= 0.0
    assert len(result.equity_curve) > 0


@pytest.mark.asyncio
async def test_backtest_empty_history_returns_zeros(db: AsyncSQLiteDB) -> None:
    engine = BacktestEngine(db)
    result = await engine.run(
        market_id="UNKNOWN", gamma=0.1, kappa=1.5, min_edge=0.03,
    )
    assert result.num_trades == 0
    assert result.total_pnl == 0.0


@pytest.mark.asyncio
async def test_param_optimizer_persists_top_rows(db: AsyncSQLiteDB) -> None:
    opt = ParamOptimizer(db)
    # Small grid to keep the test fast.
    small = {
        "gamma": [0.1, 0.2],
        "kappa": [1.5, 2.0],
        "min_edge": [0.02, 0.03],
    }
    out = await opt.grid_search("BTC-15min-up", grid=small)
    assert "best" in out
    assert out["best"]["market_id"] == "BTC-15min-up"
    assert len(out["top"]) > 0

    saved = await db.get_top_backtest_results("BTC-15min-up", limit=10)
    # 2 * 2 * 2 = 8 combos persisted
    assert len(saved) == 8


@pytest.mark.asyncio
async def test_deterministic_fill_model(db: AsyncSQLiteDB) -> None:
    engine = BacktestEngine(db)
    a = await engine.run(
        market_id="BTC-15min-up", gamma=0.1, kappa=1.5, min_edge=0.02,
    )
    b = await engine.run(
        market_id="BTC-15min-up", gamma=0.1, kappa=1.5, min_edge=0.02,
    )
    # Same inputs + deterministic fill model -> identical outputs.
    assert a.total_pnl == b.total_pnl
    assert a.num_trades == b.num_trades
