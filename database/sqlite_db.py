"""SQLite persistence layer.

Fast local store for trades, market snapshots, daily PnL and risk events.
Every inserted row carries `synced=0`; the Phase-2 `sync_manager` will
push unsynced rows to Supabase and flip the flag without touching the
hot path of the bot.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, date
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

import aiosqlite

from bot.config import get_config
from bot.utils.logger import get_logger


log = get_logger(__name__)


SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        market_id TEXT NOT NULL,
        token_id TEXT NOT NULL,
        side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
        price TEXT NOT NULL,
        size TEXT NOT NULL,
        fee TEXT NOT NULL DEFAULT '0',
        order_id TEXT,
        trade_id TEXT,
        mode TEXT NOT NULL,
        pnl TEXT,
        synced INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_trades_ts ON trades(ts)",
    "CREATE INDEX IF NOT EXISTS idx_trades_synced ON trades(synced)",
    """
    CREATE TABLE IF NOT EXISTS market_state (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        market_id TEXT NOT NULL,
        token_id TEXT NOT NULL,
        mid TEXT NOT NULL,
        best_bid TEXT,
        best_ask TEXT,
        sigma TEXT,
        inventory TEXT,
        bid_quote TEXT,
        ask_quote TEXT,
        spread TEXT,
        synced INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_market_state_ts ON market_state(ts)",
    "CREATE INDEX IF NOT EXISTS idx_market_state_synced ON market_state(synced)",
    """
    CREATE TABLE IF NOT EXISTS daily_pnl (
        day TEXT PRIMARY KEY,
        realized TEXT NOT NULL DEFAULT '0',
        unrealized TEXT NOT NULL DEFAULT '0',
        fees TEXT NOT NULL DEFAULT '0',
        trade_count INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL,
        synced INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS risk_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        kind TEXT NOT NULL,
        severity TEXT NOT NULL,
        message TEXT NOT NULL,
        metadata TEXT,
        synced INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_risk_events_ts ON risk_events(ts)",
    "CREATE INDEX IF NOT EXISTS idx_risk_events_synced ON risk_events(synced)",
)


def _now_iso() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _dec_str(value: Decimal | float | int | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return str(value)
    return str(Decimal(str(value)))


@dataclass
class TradeRecord:
    market_id: str
    token_id: str
    side: str
    price: Decimal
    size: Decimal
    fee: Decimal = Decimal("0")
    order_id: str | None = None
    trade_id: str | None = None
    mode: str = "dry_run"
    pnl: Decimal | None = None
    ts: str | None = None


@dataclass
class MarketStateRecord:
    market_id: str
    token_id: str
    mid: Decimal
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None
    sigma: Decimal | None = None
    inventory: Decimal | None = None
    bid_quote: Decimal | None = None
    ask_quote: Decimal | None = None
    spread: Decimal | None = None
    ts: str | None = None


@dataclass
class RiskEventRecord:
    kind: str
    severity: str
    message: str
    metadata: dict[str, Any] | None = None
    ts: str | None = None


class SQLiteDB:
    """Async thin wrapper over aiosqlite providing the bot's persistence API."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._path = Path(db_path) if db_path else get_config().database.sqlite_path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        if self._conn is not None:
            return
        self._conn = await aiosqlite.connect(self._path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA synchronous=NORMAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._apply_schema()
        log.info("sqlite connected at %s", self._path)

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def _apply_schema(self) -> None:
        assert self._conn is not None
        for stmt in SCHEMA_STATEMENTS:
            await self._conn.execute(stmt)
        await self._conn.commit()

    def _require(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("SQLiteDB.connect() must be awaited before use")
        return self._conn

    async def insert_trade(self, trade: TradeRecord) -> int:
        conn = self._require()
        cur = await conn.execute(
            """
            INSERT INTO trades
                (ts, market_id, token_id, side, price, size, fee,
                 order_id, trade_id, mode, pnl, synced)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                trade.ts or _now_iso(),
                trade.market_id,
                trade.token_id,
                trade.side.upper(),
                _dec_str(trade.price),
                _dec_str(trade.size),
                _dec_str(trade.fee) or "0",
                trade.order_id,
                trade.trade_id,
                trade.mode,
                _dec_str(trade.pnl),
            ),
        )
        await conn.commit()
        return int(cur.lastrowid or 0)

    async def insert_market_state(self, state: MarketStateRecord) -> int:
        conn = self._require()
        cur = await conn.execute(
            """
            INSERT INTO market_state
                (ts, market_id, token_id, mid, best_bid, best_ask,
                 sigma, inventory, bid_quote, ask_quote, spread, synced)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                state.ts or _now_iso(),
                state.market_id,
                state.token_id,
                _dec_str(state.mid),
                _dec_str(state.best_bid),
                _dec_str(state.best_ask),
                _dec_str(state.sigma),
                _dec_str(state.inventory),
                _dec_str(state.bid_quote),
                _dec_str(state.ask_quote),
                _dec_str(state.spread),
            ),
        )
        await conn.commit()
        return int(cur.lastrowid or 0)

    async def insert_risk_event(self, event: RiskEventRecord) -> int:
        conn = self._require()
        cur = await conn.execute(
            """
            INSERT INTO risk_events (ts, kind, severity, message, metadata, synced)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (
                event.ts or _now_iso(),
                event.kind,
                event.severity,
                event.message,
                json.dumps(event.metadata) if event.metadata else None,
            ),
        )
        await conn.commit()
        return int(cur.lastrowid or 0)

    async def upsert_daily_pnl(
        self,
        *,
        day: date | str | None = None,
        realized_delta: Decimal = Decimal("0"),
        unrealized: Decimal | None = None,
        fees_delta: Decimal = Decimal("0"),
        trade_count_delta: int = 0,
    ) -> None:
        conn = self._require()
        day_str = (
            day.isoformat() if isinstance(day, date)
            else (day or date.today().isoformat())
        )
        row = await (await conn.execute(
            "SELECT realized, unrealized, fees, trade_count FROM daily_pnl WHERE day = ?",
            (day_str,),
        )).fetchone()

        if row is None:
            await conn.execute(
                """
                INSERT INTO daily_pnl
                    (day, realized, unrealized, fees, trade_count, updated_at, synced)
                VALUES (?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    day_str,
                    _dec_str(realized_delta) or "0",
                    _dec_str(unrealized) or "0",
                    _dec_str(fees_delta) or "0",
                    trade_count_delta,
                    _now_iso(),
                ),
            )
        else:
            new_realized = Decimal(row["realized"]) + realized_delta
            new_fees = Decimal(row["fees"]) + fees_delta
            new_count = int(row["trade_count"]) + trade_count_delta
            new_unrealized = (
                unrealized if unrealized is not None else Decimal(row["unrealized"])
            )
            await conn.execute(
                """
                UPDATE daily_pnl
                SET realized = ?, unrealized = ?, fees = ?, trade_count = ?,
                    updated_at = ?, synced = 0
                WHERE day = ?
                """,
                (
                    _dec_str(new_realized),
                    _dec_str(new_unrealized),
                    _dec_str(new_fees),
                    new_count,
                    _now_iso(),
                    day_str,
                ),
            )
        await conn.commit()

    async def get_daily_pnl(self, day: date | str | None = None) -> dict[str, Any] | None:
        conn = self._require()
        day_str = (
            day.isoformat() if isinstance(day, date)
            else (day or date.today().isoformat())
        )
        cur = await conn.execute(
            "SELECT day, realized, unrealized, fees, trade_count, updated_at "
            "FROM daily_pnl WHERE day = ?",
            (day_str,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def recent_trades(self, limit: int = 100) -> list[dict[str, Any]]:
        conn = self._require()
        cur = await conn.execute(
            "SELECT * FROM trades ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def unsynced(self, table: str, limit: int = 500) -> list[dict[str, Any]]:
        if table not in {"trades", "market_state", "daily_pnl", "risk_events"}:
            raise ValueError(f"unknown table {table!r}")
        conn = self._require()
        cur = await conn.execute(
            f"SELECT * FROM {table} WHERE synced = 0 LIMIT ?",  # noqa: S608 - table whitelisted
            (limit,),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def mark_synced(self, table: str, ids: Iterable[int]) -> None:
        if table not in {"trades", "market_state", "risk_events"}:
            raise ValueError(f"cannot mark synced on {table!r}")
        ids = list(ids)
        if not ids:
            return
        conn = self._require()
        placeholders = ",".join("?" for _ in ids)
        await conn.execute(
            f"UPDATE {table} SET synced = 1 WHERE id IN ({placeholders})",  # noqa: S608
            ids,
        )
        await conn.commit()

    async def mark_daily_pnl_synced(self, days: Iterable[str]) -> None:
        days = list(days)
        if not days:
            return
        conn = self._require()
        placeholders = ",".join("?" for _ in days)
        await conn.execute(
            f"UPDATE daily_pnl SET synced = 1 WHERE day IN ({placeholders})",  # noqa: S608
            days,
        )
        await conn.commit()
