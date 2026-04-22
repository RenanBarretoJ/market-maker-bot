"""Parameter optimizer.

Runs `BacktestEngine` across a grid of (gamma, kappa, min_edge) triples
and ranks by Sharpe ratio. Persists every result into SQLite's
`backtest_results` table so the dashboard's Backtesting tab can show the
top-N table and the user can click "Apply to live bot".
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from backtesting.backtest_engine import BacktestEngine, BacktestResult
from bot.utils.logger import get_logger
from database.sqlite_db import AsyncSQLiteDB


log = get_logger(__name__)


DEFAULT_GRID: dict[str, list[float]] = {
    "gamma": [0.05, 0.1, 0.15, 0.2, 0.25],
    "kappa": [1.0, 1.5, 2.0, 2.5],
    "min_edge": [0.02, 0.025, 0.03, 0.035, 0.04],
}


@dataclass
class OptimizerResult:
    best: BacktestResult
    top: list[BacktestResult]

    def to_dict(self) -> dict[str, Any]:
        return {
            "best": self.best.to_dict(),
            "top": [r.to_dict() for r in self.top],
        }


class ParamOptimizer:
    """Grid-search over the default parameter set (100 combinations)."""

    def __init__(
        self,
        db: AsyncSQLiteDB,
        engine: BacktestEngine | None = None,
    ) -> None:
        self._db = db
        self._engine = engine or BacktestEngine(db)

    async def grid_search(
        self,
        market_id: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        grid: dict[str, list[float]] | None = None,
    ) -> dict[str, Any]:
        grid = grid or DEFAULT_GRID
        combos = [
            (g, k, e)
            for g in grid["gamma"]
            for k in grid["kappa"]
            for e in grid["min_edge"]
        ]
        log.info("param_optimizer: grid_search on %s (%d combos)",
                 market_id, len(combos))

        results: list[BacktestResult] = []
        for g, k, e in combos:
            r = await self._engine.run(
                market_id=market_id,
                start_date=start_date, end_date=end_date,
                gamma=g, kappa=k, min_edge=e,
            )
            results.append(r)
            try:
                await self._db.insert_backtest_result(
                    market_id=market_id,
                    start_date=start_date or "",
                    end_date=end_date or "",
                    gamma=g, kappa=k, min_edge=e,
                    total_pnl=r.total_pnl, num_trades=r.num_trades,
                    fill_rate=r.fill_rate, max_drawdown=r.max_drawdown,
                    sharpe_ratio=r.sharpe_ratio,
                )
            except Exception as exc:  # pragma: no cover - defensive
                log.warning("failed to persist backtest row: %s", exc)

        results.sort(key=lambda r: r.sharpe_ratio, reverse=True)
        top = results[:3]
        best = top[0] if top else results[0]
        log.info("param_optimizer best: gamma=%.3f kappa=%.3f edge=%.3f "
                 "Sharpe=%.2f PnL=%+.2f",
                 best.gamma, best.kappa, best.min_edge,
                 best.sharpe_ratio, best.total_pnl)
        return OptimizerResult(best=best, top=top).to_dict()
