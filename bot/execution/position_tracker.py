"""Position + PnL tracker.

Keeps the authoritative ledger of realized and unrealized PnL per market
and aggregates them into `daily_pnl` / `total_exposure` for the kill
switch. PnL is booked on round-trip: once inventory returns toward zero
we credit the difference between buy and sell weighted-average prices
times the cleared size, minus fees.

Everything is float64 so callers can mix this into numpy / chart code
cheaply. Persistence lives in SQLite via `AsyncSQLiteDB.insert_trade`.

On bot restart, ``load_from_db`` replays historical trades to rehydrate
ledgers — the in-memory state is a deterministic projection of the
trades table. This is the contract that lets us survive crashes without
forgetting positions.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any


@dataclass
class MarketLedger:
    inventory: float = 0.0         # signed size
    avg_price: float = 0.0         # weighted-average entry price
    realized_pnl: float = 0.0
    fees: float = 0.0
    trades: int = 0
    last_mid: float = 0.0

    def add_fill(self, side: str, price: float, size: float, fee: float) -> float:
        """Apply a fill. Returns realized PnL booked by *this* fill."""
        side = side.upper()
        direction = 1.0 if side in ("BID", "BUY") else -1.0
        trade_size = direction * float(size)
        trade_pnl = 0.0
        fee = float(fee)

        new_inv = self.inventory + trade_size

        # Same sign (or opening from flat) -> update weighted avg, no realized PnL.
        if self.inventory == 0 or (self.inventory > 0 and trade_size > 0) \
                or (self.inventory < 0 and trade_size < 0):
            total_size = abs(self.inventory) + abs(trade_size)
            if total_size > 0:
                self.avg_price = (
                    abs(self.inventory) * self.avg_price
                    + abs(trade_size) * float(price)
                ) / total_size
            self.inventory = new_inv
        else:
            # Opposite sign -> book realized PnL on the min(|existing|, |new|) leg.
            closing = min(abs(self.inventory), abs(trade_size))
            if self.inventory > 0:
                # Had long, selling: profit = (sell_price - avg_price) * closing
                trade_pnl = (float(price) - self.avg_price) * closing
            else:
                # Had short, buying back: profit = (avg_price - buy_price) * closing
                trade_pnl = (self.avg_price - float(price)) * closing

            self.realized_pnl += trade_pnl
            self.inventory = new_inv
            if abs(self.inventory) < 1e-9:
                self.inventory = 0.0
                self.avg_price = 0.0
            elif (self.inventory > 0) != (self.inventory - trade_size > 0):
                # Flipped sides; any remaining size opens a new position at trade price.
                self.avg_price = float(price)

        self.realized_pnl -= fee
        self.fees += fee
        self.trades += 1
        return trade_pnl - fee


class PositionTracker:
    """Aggregates `MarketLedger`s and exposes rollups for the kill switch."""

    def __init__(self) -> None:
        self._ledgers: dict[str, MarketLedger] = {}

    def _ledger(self, market_id: str) -> MarketLedger:
        led = self._ledgers.get(market_id)
        if led is None:
            led = MarketLedger()
            self._ledgers[market_id] = led
        return led

    def update_fill(
        self, market_id: str, side: str, price: float, size: float, fee: float = 0.0,
    ) -> float:
        return self._ledger(market_id).add_fill(side, price, size, fee)

    def update_mid(self, market_id: str, mid: float) -> None:
        self._ledger(market_id).last_mid = float(mid)

    def get_realized_pnl(self, market_id: str | None = None) -> float:
        if market_id is None:
            return sum(l.realized_pnl for l in self._ledgers.values())
        return self._ledger(market_id).realized_pnl

    def get_unrealized_pnl(self, market_id: str, current_price: float | None = None) -> float:
        led = self._ledgers.get(market_id)
        if led is None or led.inventory == 0:
            return 0.0
        price = float(current_price) if current_price is not None else led.last_mid
        if price <= 0:
            return 0.0
        if led.inventory > 0:
            return (price - led.avg_price) * led.inventory
        return (led.avg_price - price) * abs(led.inventory)

    def get_total_exposure(self) -> float:
        return sum(abs(l.inventory) * (l.last_mid or 1.0) for l in self._ledgers.values())

    def get_daily_pnl(self) -> float:
        return self.get_realized_pnl()

    def get_inventory(self, market_id: str) -> float:
        return self._ledger(market_id).inventory

    def all_inventories(self) -> dict[str, float]:
        return {mid: l.inventory for mid, l in self._ledgers.items()}

    def snapshot(self) -> dict[str, dict[str, float]]:
        return {
            mid: {
                "inventory": l.inventory,
                "avg_price": l.avg_price,
                "realized_pnl": l.realized_pnl,
                "fees": l.fees,
                "trades": float(l.trades),
                "last_mid": l.last_mid,
            }
            for mid, l in self._ledgers.items()
        }

    async def load_from_db(self, db: Any) -> int:
        """Rehydrate ledgers by replaying historical trades.

        Idempotent: clears in-memory state, then re-applies every fill in
        ``trades`` ordered by id. Returns the number of fills replayed.

        Contract: ``trades`` is the source of truth — manual rows or DB
        edits will produce different in-memory state. That's intentional;
        we don't allow phantom state.
        """
        self._ledgers.clear()
        # Pull every trade in id order. The cap (1M) is a safety bound;
        # real workloads will hit a few thousand at most per restart.
        rows = await db.get_recent_trades(n=1_000_000)
        rows.sort(key=lambda r: int(r["id"]))
        replayed = 0
        for r in rows:
            try:
                self._ledger(r["market_id"]).add_fill(
                    str(r["side"]),
                    float(r["price"]),
                    float(r["size"]),
                    float(r.get("fee") or 0.0),
                )
                replayed += 1
            except Exception:  # malformed row — skip but don't poison state
                continue
        return replayed
