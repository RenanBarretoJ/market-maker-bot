"""Local SQLite store.

Fast, zero-dependency persistence for trades, market state, daily PnL
and risk events. The bot never blocks on the network for this: every
insert carries `synced=0` and the Phase-3 `sync_manager` ships rows to
Supabase out-of-band. The bot keeps trading even when offline.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

import aiosqlite

from bot.config import PROJECT_ROOT, sqlite_path
from bot.utils.logger import get_logger


log = get_logger(__name__)

SCHEMA_FILE = PROJECT_ROOT / "database" / "schema_local.sql"


def _now_iso() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


class AsyncSQLiteDB:
    """Async wrapper over aiosqlite with schema bootstrap + the bot's API."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or sqlite_path()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: aiosqlite.Connection | None = None

    async def init_db(self) -> None:
        """Open connection, apply PRAGMAs, and run `schema_local.sql`."""
        if self._conn is not None:
            return
        self._conn = await aiosqlite.connect(self._path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA synchronous=NORMAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        schema = SCHEMA_FILE.read_text(encoding="utf-8")
        await self._conn.executescript(schema)
        await self._migrate()
        await self._conn.commit()
        log.info("SQLite ready at %s", self._path)

    async def _migrate(self) -> None:
        """Idempotent ALTER TABLEs for schema evolution between runs.

        SQLite has no `ADD COLUMN IF NOT EXISTS`, so we peek at PRAGMA
        table_info and only apply additive changes we haven't applied yet.
        """
        assert self._conn is not None
        cur = await self._conn.execute("PRAGMA table_info(trades)")
        cols = {row[1] for row in await cur.fetchall()}
        if "fill_mid" not in cols:
            await self._conn.execute("ALTER TABLE trades ADD COLUMN fill_mid REAL")
            log.info("migrated: trades.fill_mid added")

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("AsyncSQLiteDB.init_db() must be awaited first")
        return self._conn

    # ---------- trades ----------

    async def insert_trade(
        self,
        market_id: str,
        platform: str,
        side: str,
        price: float,
        size: float,
        fee: float = 0.0,
        pnl: float | None = None,
        fill_mid: float | None = None,
    ) -> int:
        conn = self._require()
        cur = await conn.execute(
            """
            INSERT INTO trades
                (market_id, platform, side, price, size, fee, pnl,
                 fill_mid, executed_at, synced)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                market_id, platform, side.upper(),
                float(price), float(size), float(fee),
                float(pnl) if pnl is not None else None,
                float(fill_mid) if fill_mid is not None else None,
                _now_iso(),
            ),
        )
        await conn.commit()
        return int(cur.lastrowid or 0)

    async def get_recent_trades(self, n: int = 50) -> list[dict[str, Any]]:
        conn = self._require()
        cur = await conn.execute(
            "SELECT * FROM trades ORDER BY id DESC LIMIT ?",
            (int(n),),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_unsynced_trades(self, limit: int = 200) -> list[dict[str, Any]]:
        conn = self._require()
        cur = await conn.execute(
            "SELECT * FROM trades WHERE synced = 0 ORDER BY id ASC LIMIT ?",
            (int(limit),),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def mark_trades_synced(self, ids: Iterable[int]) -> None:
        ids = [int(i) for i in ids]
        if not ids:
            return
        conn = self._require()
        placeholders = ",".join("?" for _ in ids)
        await conn.execute(
            f"UPDATE trades SET synced = 1 WHERE id IN ({placeholders})",  # noqa: S608
            ids,
        )
        await conn.commit()

    # ---------- market state ----------

    async def update_market_state(
        self,
        market_id: str,
        platform: str,
        bid: float | None,
        ask: float | None,
        mid: float | None,
        inventory: float = 0.0,
        unrealized_pnl: float = 0.0,
    ) -> None:
        conn = self._require()
        await conn.execute(
            """
            INSERT INTO market_state
                (market_id, platform, bid, ask, mid, inventory,
                 unrealized_pnl, last_update)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(market_id) DO UPDATE SET
                platform       = excluded.platform,
                bid            = excluded.bid,
                ask            = excluded.ask,
                mid            = excluded.mid,
                inventory      = excluded.inventory,
                unrealized_pnl = excluded.unrealized_pnl,
                last_update    = excluded.last_update
            """,
            (
                market_id, platform,
                float(bid) if bid is not None else None,
                float(ask) if ask is not None else None,
                float(mid) if mid is not None else None,
                float(inventory), float(unrealized_pnl),
                _now_iso(),
            ),
        )
        await conn.commit()

    async def get_all_market_states(self) -> list[dict[str, Any]]:
        conn = self._require()
        cur = await conn.execute("SELECT * FROM market_state")
        return [dict(r) for r in await cur.fetchall()]

    # ---------- risk events ----------

    async def insert_risk_event(
        self,
        event_type: str,
        reason: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> int:
        conn = self._require()
        cur = await conn.execute(
            """
            INSERT INTO risk_events (event_type, reason, details, occurred_at, synced)
            VALUES (?, ?, ?, ?, 0)
            """,
            (
                event_type,
                reason,
                json.dumps(details) if details else None,
                _now_iso(),
            ),
        )
        await conn.commit()
        return int(cur.lastrowid or 0)

    async def get_unsynced_risk_events(self, limit: int = 200) -> list[dict[str, Any]]:
        conn = self._require()
        cur = await conn.execute(
            "SELECT * FROM risk_events WHERE synced = 0 ORDER BY id ASC LIMIT ?",
            (int(limit),),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def mark_risk_events_synced(self, ids: Iterable[int]) -> None:
        ids = [int(i) for i in ids]
        if not ids:
            return
        conn = self._require()
        placeholders = ",".join("?" for _ in ids)
        await conn.execute(
            f"UPDATE risk_events SET synced = 1 WHERE id IN ({placeholders})",  # noqa: S608
            ids,
        )
        await conn.commit()

    # ---------- daily pnl ----------

    async def update_daily_pnl(
        self,
        day: str | date | None = None,
        realized_pnl: float = 0.0,
        num_trades: int = 0,
        fill_rate: float = 0.0,
        capital_end: float | None = None,
    ) -> None:
        day_str = (
            day.isoformat() if isinstance(day, date)
            else (day or date.today().isoformat())
        )
        conn = self._require()
        await conn.execute(
            """
            INSERT INTO daily_pnl
                (date, realized_pnl, num_trades, fill_rate, capital_end, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(date) DO UPDATE SET
                realized_pnl = excluded.realized_pnl,
                num_trades   = excluded.num_trades,
                fill_rate    = excluded.fill_rate,
                capital_end  = excluded.capital_end,
                updated_at   = excluded.updated_at
            """,
            (
                day_str,
                float(realized_pnl),
                int(num_trades),
                float(fill_rate),
                float(capital_end) if capital_end is not None else None,
                _now_iso(),
            ),
        )
        await conn.commit()

    async def get_daily_pnl(self, day: str | date | None = None) -> dict[str, Any]:
        day_str = (
            day.isoformat() if isinstance(day, date)
            else (day or date.today().isoformat())
        )
        conn = self._require()
        cur = await conn.execute(
            "SELECT * FROM daily_pnl WHERE date = ?", (day_str,),
        )
        row = await cur.fetchone()
        if row is None:
            return {
                "date": day_str,
                "realized_pnl": 0.0,
                "num_trades": 0,
                "fill_rate": 0.0,
                "capital_end": None,
            }
        return dict(row)

    async def get_daily_pnl_history(self, days: int = 30) -> list[dict[str, Any]]:
        conn = self._require()
        cur = await conn.execute(
            "SELECT * FROM daily_pnl ORDER BY date DESC LIMIT ?", (int(days),),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_unsynced_daily_pnl(self) -> list[dict[str, Any]]:
        # daily_pnl rows are always keyed on date; we upsert the current day to Supabase.
        conn = self._require()
        cur = await conn.execute(
            "SELECT * FROM daily_pnl ORDER BY date DESC LIMIT 31",
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_equity_curve(self, hours: int = 24) -> list[dict[str, Any]]:
        """Running cumulative PnL for the last `hours` hours of trades."""
        conn = self._require()
        cur = await conn.execute(
            """
            SELECT executed_at, pnl
            FROM trades
            WHERE executed_at >= datetime('now', ?)
              AND pnl IS NOT NULL
            ORDER BY id ASC
            """,
            (f"-{int(hours)} hours",),
        )
        rows = await cur.fetchall()
        cum = 0.0
        curve: list[dict[str, Any]] = []
        for r in rows:
            cum += float(r["pnl"] or 0.0)
            curve.append({"ts": r["executed_at"], "pnl": cum})
        return curve

    # ---------- backtesting ----------

    async def insert_backtest_result(
        self,
        market_id: str,
        start_date: str,
        end_date: str,
        gamma: float,
        kappa: float,
        min_edge: float,
        total_pnl: float,
        num_trades: int,
        fill_rate: float,
        max_drawdown: float,
        sharpe_ratio: float,
    ) -> int:
        conn = self._require()
        cur = await conn.execute(
            """
            INSERT INTO backtest_results
                (market_id, start_date, end_date, gamma, kappa, min_edge,
                 total_pnl, num_trades, fill_rate, max_drawdown, sharpe_ratio)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                market_id, start_date, end_date,
                float(gamma), float(kappa), float(min_edge),
                float(total_pnl), int(num_trades), float(fill_rate),
                float(max_drawdown), float(sharpe_ratio),
            ),
        )
        await conn.commit()
        return int(cur.lastrowid or 0)

    # ---------- markouts ----------

    async def fills_pending_markout(
        self, horizon_seconds: int, max_age_seconds: int = 24 * 3600,
    ) -> list[dict[str, Any]]:
        """Fills old enough to be marked out at `horizon_seconds` but not yet."""
        conn = self._require()
        cur = await conn.execute(
            """
            SELECT t.id, t.market_id, t.platform, t.side, t.price, t.size,
                   t.fill_mid, t.executed_at
            FROM trades t
            WHERE t.fill_mid IS NOT NULL
              AND (julianday('now') - julianday(t.executed_at)) * 86400 >= ?
              AND (julianday('now') - julianday(t.executed_at)) * 86400 <= ?
              AND NOT EXISTS (
                  SELECT 1 FROM markouts m
                  WHERE m.trade_id = t.id AND m.horizon_seconds = ?
              )
            ORDER BY t.id ASC
            LIMIT 200
            """,
            (int(horizon_seconds), int(max_age_seconds), int(horizon_seconds)),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def insert_markout(
        self,
        *,
        trade_id: int,
        market_id: str,
        horizon_seconds: int,
        mid_at_horizon: float,
        markout: float,
        markout_pnl: float,
        drift: float,
    ) -> int:
        conn = self._require()
        try:
            cur = await conn.execute(
                """
                INSERT INTO markouts
                    (trade_id, market_id, horizon_seconds, mid_at_horizon,
                     markout, markout_pnl, drift, synced)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    int(trade_id), market_id, int(horizon_seconds),
                    float(mid_at_horizon), float(markout),
                    float(markout_pnl), float(drift),
                ),
            )
            await conn.commit()
            return int(cur.lastrowid or 0)
        except Exception:
            # UNIQUE(trade_id, horizon_seconds) violation = already computed; skip.
            return 0

    async def get_latest_mid(self, market_id: str) -> float | None:
        conn = self._require()
        cur = await conn.execute(
            "SELECT mid FROM market_state WHERE market_id = ?",
            (market_id,),
        )
        row = await cur.fetchone()
        if row is None or row[0] is None:
            return None
        return float(row[0])

    async def markout_summary(
        self, market_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Aggregate markout stats per (market_id, horizon_seconds)."""
        conn = self._require()
        where = ""
        params: list[Any] = []
        if market_id:
            where = "WHERE market_id = ?"
            params.append(market_id)
        cur = await conn.execute(
            f"""
            SELECT market_id, horizon_seconds,
                   COUNT(*)                    AS n,
                   AVG(markout)                AS avg_markout,
                   AVG(markout_pnl)            AS avg_pnl,
                   SUM(markout_pnl)            AS total_pnl,
                   AVG(CASE WHEN markout > 0 THEN 1.0 ELSE 0.0 END) AS hit_rate,
                   AVG(drift)                  AS avg_drift
            FROM markouts
            {where}
            GROUP BY market_id, horizon_seconds
            ORDER BY market_id, horizon_seconds
            """,
            params,
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_top_backtest_results(
        self, market_id: str | None = None, limit: int = 10,
    ) -> list[dict[str, Any]]:
        conn = self._require()
        if market_id:
            cur = await conn.execute(
                "SELECT * FROM backtest_results WHERE market_id = ? "
                "ORDER BY sharpe_ratio DESC LIMIT ?",
                (market_id, int(limit)),
            )
        else:
            cur = await conn.execute(
                "SELECT * FROM backtest_results ORDER BY sharpe_ratio DESC LIMIT ?",
                (int(limit),),
            )
        return [dict(r) for r in await cur.fetchall()]
