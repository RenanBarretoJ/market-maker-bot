"""Backtest engine.

Replays historical `market_state` snapshots from SQLite as if the bot
were live: at each tick it asks `StoikovModel` for (bid, ask), models a
fill probability driven by spread and recent book activity, and accrues
PnL. Outputs realized PnL, fill rate, max drawdown, Sharpe, and an
equity curve for plotting.

Simple intentionally — the goal is parameter comparison, not perfectly
simulating adverse selection. When richer historical data is available
(Phase 6+), we can swap the fill model for a match-against-book model.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from bot.pricing.stoikov import StoikovModel
from bot.utils.logger import get_logger
from database.sqlite_db import AsyncSQLiteDB


log = get_logger(__name__)


@dataclass
class BacktestResult:
    market_id: str
    gamma: float
    kappa: float
    min_edge: float
    total_pnl: float
    num_trades: int
    fill_rate: float
    max_drawdown: float
    sharpe_ratio: float
    equity_curve: list[dict[str, float]] = field(default_factory=list)
    start_date: str | None = None
    end_date: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "market_id": self.market_id,
            "gamma": self.gamma,
            "kappa": self.kappa,
            "min_edge": self.min_edge,
            "total_pnl": self.total_pnl,
            "num_trades": self.num_trades,
            "fill_rate": self.fill_rate,
            "max_drawdown": self.max_drawdown,
            "sharpe_ratio": self.sharpe_ratio,
            "equity_curve": self.equity_curve,
            "start_date": self.start_date,
            "end_date": self.end_date,
        }


class BacktestEngine:
    """Replays SQLite history through the Stoikov pricer for parameter search."""

    def __init__(self, db: AsyncSQLiteDB) -> None:
        self._db = db

    async def run(
        self,
        *,
        market_id: str,
        start_date: str | None = None,
        end_date: str | None = None,
        gamma: float = 0.1,
        kappa: float = 1.5,
        min_edge: float = 0.03,
        order_size: float = 10.0,
        fee_per_trade: float = 0.0,
        ttl_hours: float = 0.25,
    ) -> BacktestResult:
        ticks = await self._load_ticks(market_id, start_date, end_date)
        if len(ticks) < 2:
            return BacktestResult(
                market_id=market_id, gamma=gamma, kappa=kappa, min_edge=min_edge,
                total_pnl=0.0, num_trades=0, fill_rate=0.0,
                max_drawdown=0.0, sharpe_ratio=0.0,
                start_date=start_date, end_date=end_date,
            )

        pricer = StoikovModel(gamma=gamma, kappa=kappa)
        sigma = self._realized_sigma([t["mid"] for t in ticks])

        inventory = 0.0
        avg_price = 0.0
        cum_pnl = 0.0
        placed = 0
        filled = 0
        equity: list[dict[str, float]] = []
        pnl_returns: list[float] = []
        peak = 0.0
        max_dd = 0.0

        for i, tick in enumerate(ticks):
            mid = float(tick["mid"])
            if mid <= 0:
                continue
            spread_obs = (
                float(tick["ask"]) - float(tick["bid"])
                if tick.get("ask") is not None and tick.get("bid") is not None
                else 0.02
            )

            bid, ask = pricer.compute_quotes(
                mid=mid, inventory=inventory, sigma=sigma, ttl_hours=ttl_hours,
            )
            if ask - bid < min_edge:
                equity.append({"ts": tick["last_update"], "pnl": cum_pnl})
                continue

            placed += 2
            # Fill probability: tighter quote relative to observed spread -> more fills.
            prob = _fill_prob(spread_obs=spread_obs, our_spread=ask - bid)
            for side, price in (("BID", bid), ("ASK", ask)):
                if _coin_flip(prob, seed=i * 7 + (0 if side == "BID" else 1)):
                    filled += 1
                    trade_pnl = 0.0
                    if side == "BID":
                        if inventory < 0:
                            closing = min(-inventory, order_size)
                            trade_pnl += (avg_price - price) * closing
                            inventory += closing
                            if inventory == 0:
                                avg_price = 0.0
                            elif inventory > 0:
                                avg_price = price
                            remaining = order_size - closing
                            if remaining > 0:
                                avg_price = (
                                    avg_price * abs(inventory)
                                    + price * remaining
                                ) / (abs(inventory) + remaining) if inventory != 0 else price
                                inventory += remaining
                        else:
                            total = inventory + order_size
                            avg_price = (avg_price * inventory + price * order_size) / total if total > 0 else price
                            inventory = total
                    else:  # ASK
                        if inventory > 0:
                            closing = min(inventory, order_size)
                            trade_pnl += (price - avg_price) * closing
                            inventory -= closing
                            if inventory == 0:
                                avg_price = 0.0
                            elif inventory < 0:
                                avg_price = price
                            remaining = order_size - closing
                            if remaining > 0:
                                avg_price = price if inventory == 0 else avg_price
                                inventory -= remaining
                        else:
                            total = abs(inventory) + order_size
                            avg_price = (avg_price * abs(inventory) + price * order_size) / total if total > 0 else price
                            inventory -= order_size
                    cum_pnl += trade_pnl - fee_per_trade
                    pnl_returns.append(trade_pnl - fee_per_trade)

            peak = max(peak, cum_pnl)
            dd = cum_pnl - peak
            max_dd = min(max_dd, dd)
            equity.append({"ts": tick["last_update"], "pnl": cum_pnl})

        sharpe = _sharpe(pnl_returns)
        fill_rate = (filled / placed * 100.0) if placed > 0 else 0.0

        return BacktestResult(
            market_id=market_id,
            gamma=gamma, kappa=kappa, min_edge=min_edge,
            total_pnl=cum_pnl,
            num_trades=filled,
            fill_rate=fill_rate,
            max_drawdown=max_dd,
            sharpe_ratio=sharpe,
            equity_curve=equity[-500:],  # keep the payload reasonable
            start_date=start_date,
            end_date=end_date,
        )

    async def _load_ticks(
        self, market_id: str, start_date: str | None, end_date: str | None,
    ) -> list[dict[str, Any]]:
        """Fetch historical ticks from SQLite.

        We prefer the `trades` table (price observations per fill) as a
        cheap proxy when dedicated tick history isn't available, falling
        back to the latest market_state snapshot.
        """
        conn = self._db._require()  # intentional: backtest owns the conn
        params: list[Any] = [market_id]
        where = "market_id = ?"
        if start_date:
            where += " AND executed_at >= ?"
            params.append(start_date)
        if end_date:
            where += " AND executed_at <= ?"
            params.append(end_date)
        cur = await conn.execute(
            f"""
            SELECT executed_at AS last_update,
                   price AS mid,
                   price - 0.01 AS bid,
                   price + 0.01 AS ask
            FROM trades
            WHERE {where}
            ORDER BY id ASC
            """,
            params,
        )
        rows = [dict(r) for r in await cur.fetchall()]
        if rows:
            return rows

        # Fallback: a single snapshot is enough to test parameters at the last mid.
        cur = await conn.execute(
            "SELECT last_update, mid, bid, ask FROM market_state WHERE market_id = ?",
            (market_id,),
        )
        row = await cur.fetchone()
        if row is None or row["mid"] is None:
            return []
        return [dict(row)]

    @staticmethod
    def _realized_sigma(prices: list[float]) -> float:
        if len(prices) < 3:
            return 0.05
        log_returns: list[float] = []
        for i in range(1, len(prices)):
            a, b = prices[i - 1], prices[i]
            if a > 0 and b > 0:
                log_returns.append(math.log(b / a))
        if len(log_returns) < 2:
            return 0.05
        mean = sum(log_returns) / len(log_returns)
        var = sum((r - mean) ** 2 for r in log_returns) / (len(log_returns) - 1)
        return max(0.005, min(0.5, math.sqrt(var)))


def _fill_prob(*, spread_obs: float, our_spread: float) -> float:
    """P(fill per tick) = min(1, volume_proxy / (volume_proxy + our_spread * 5000)).

    We approximate volume_proxy by the observed spread (tighter market ==
    more intensity). Shipped as a formula so every parameter set is
    evaluated consistently even across different market regimes.
    """
    volume_proxy = max(spread_obs, 0.001) * 100.0
    denom = volume_proxy + our_spread * 5000.0
    if denom <= 0:
        return 0.0
    return min(1.0, volume_proxy / denom)


def _coin_flip(prob: float, *, seed: int) -> bool:
    """Deterministic coin-flip so backtests are reproducible across runs."""
    # Mulberry32-ish 32-bit mix.
    x = (seed * 2654435761) & 0xFFFFFFFF
    x ^= x >> 16
    x = (x * 0x85ebca6b) & 0xFFFFFFFF
    x ^= x >> 13
    return (x / 0x100000000) < max(0.0, min(1.0, prob))


def _sharpe(returns: list[float]) -> float:
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    var = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    if var <= 0:
        return 0.0
    # Annualize assuming ~252 "ticks" as one trading day equivalent; the
    # absolute number matters less than the relative ordering across params.
    return (mean / math.sqrt(var)) * math.sqrt(252)
