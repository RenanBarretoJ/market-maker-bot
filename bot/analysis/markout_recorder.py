"""Markout recorder — adverse selection measurement.

For every fill we snapshot the mid at fill time (`fill_mid` column on
`trades`). This module runs a background task that periodically scans
for fills that are old enough (30s / 60s / 5min) and haven't had their
markout computed yet, snapshots the *current* mid from `market_state`,
and writes a row to the `markouts` table.

Why it matters: if our fills are consistently followed by the mid moving
AGAINST us (buys followed by price drops, sells followed by price ups),
we are the dumb money — the HFTs on the other side are picking us off
with stale quotes. Consistently negative markout_pnl means the strategy
cannot make money live no matter how cheap the fees are.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Iterable

from bot.utils.logger import get_logger
from database.sqlite_db import AsyncSQLiteDB


log = get_logger(__name__)


DEFAULT_HORIZONS: tuple[int, ...] = (30, 60, 300)


class MarkoutRecorder:
    """Periodic scanner that computes post-fill markouts.

    Runs independently of the quoting loop; missing a cycle or crashing
    mid-scan costs us a few data points but never affects trading.
    """

    def __init__(
        self,
        db: AsyncSQLiteDB,
        horizons: Iterable[int] = DEFAULT_HORIZONS,
        poll_interval_seconds: float = 5.0,
    ) -> None:
        self._db = db
        self._horizons: tuple[int, ...] = tuple(sorted(set(int(h) for h in horizons)))
        self._poll_interval = float(poll_interval_seconds)
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="markout-recorder")
        log.info("markout_recorder started (horizons=%s, poll=%.1fs)",
                 self._horizons, self._poll_interval)

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def scan_once(self) -> int:
        """Run one full pass across all horizons. Returns # markouts written."""
        total = 0
        for horizon in self._horizons:
            pending = await self._db.fills_pending_markout(horizon)
            for fill in pending:
                wrote = await self._record_one(fill, horizon)
                if wrote:
                    total += 1
        return total

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                written = await self.scan_once()
                if written:
                    log.info("markout_recorder: wrote %d markouts", written)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("markout scan failed: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll_interval)
                return
            except asyncio.TimeoutError:
                continue

    async def _record_one(self, fill: dict, horizon: int) -> bool:
        mid_now = await self._db.get_latest_mid(fill["market_id"])
        if mid_now is None:
            return False

        side = (fill["side"] or "").upper()
        fill_price = float(fill["price"])
        fill_mid = float(fill["fill_mid"]) if fill.get("fill_mid") is not None else None
        size = float(fill["size"])

        if side == "BID":
            # We bought. Positive markout = mid went up post-fill = we captured value.
            markout = mid_now - fill_price
            drift = (mid_now - fill_mid) if fill_mid is not None else 0.0
        elif side == "ASK":
            # We sold. Positive markout = mid went down = we sold high.
            markout = fill_price - mid_now
            drift = (fill_mid - mid_now) if fill_mid is not None else 0.0
        else:
            return False

        markout_pnl = markout * size

        await self._db.insert_markout(
            trade_id=int(fill["id"]),
            market_id=fill["market_id"],
            horizon_seconds=horizon,
            mid_at_horizon=mid_now,
            markout=markout,
            markout_pnl=markout_pnl,
            drift=drift,
        )
        return True
