"""Supabase sync manager.

Runs a background loop that pushes unsynced rows from SQLite to Supabase
every `supabase_sync_interval` seconds. Failures are logged and
swallowed — the bot keeps trading when Supabase is down, and flushes
queued rows the next time the sync wins. `force_sync` is called from
`main.stop()` to drain the queue on graceful shutdown.
"""
from __future__ import annotations

import asyncio

from bot.config import CONFIG
from bot.utils.logger import get_logger
from database.sqlite_db import AsyncSQLiteDB
from database.supabase_client import SupabaseClient


log = get_logger(__name__)


class SyncManager:
    """Background pusher: SQLite `synced=0` rows -> Supabase."""

    def __init__(self, db: AsyncSQLiteDB, client: SupabaseClient | None = None) -> None:
        self._db = db
        self._client = client or SupabaseClient()
        self._interval = float(CONFIG["database"]["supabase_sync_interval"])
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is not None:
            return
        if not self._client.is_enabled():
            log.info("supabase sync disabled (no SUPABASE_URL/KEY) — running offline")
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="sync-loop")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def force_sync(self) -> None:
        """Drain everything synced=0 + today's daily_pnl in one shot."""
        try:
            await self._sync_once()
        except Exception as exc:
            log.warning("force_sync failed: %s", exc)

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self._sync_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("sync loop iteration failed: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval)
                return
            except asyncio.TimeoutError:
                continue

    async def _sync_once(self) -> None:
        await self._sync_trades()
        await self._sync_risk_events()
        await self._sync_daily_pnl()

    async def _sync_trades(self) -> None:
        pending = await self._db.get_unsynced_trades(limit=200)
        if not pending:
            return
        ok = await self._client.upsert_trades(pending)
        if not ok:
            return
        await self._db.mark_trades_synced([int(r["id"]) for r in pending])
        log.info("synced %d trades to supabase", len(pending))

    async def _sync_risk_events(self) -> None:
        pending = await self._db.get_unsynced_risk_events(limit=200)
        if not pending:
            return
        ok = await self._client.upsert_risk_events(pending)
        if not ok:
            return
        await self._db.mark_risk_events_synced([int(r["id"]) for r in pending])
        log.info("synced %d risk_events to supabase", len(pending))

    async def _sync_daily_pnl(self) -> None:
        rows = await self._db.get_unsynced_daily_pnl()
        if not rows:
            return
        await self._client.upsert_daily_pnl(rows)
