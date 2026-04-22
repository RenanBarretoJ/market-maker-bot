"""Polymarket WebSocket client.

Subscribes to the market-data channel for the configured markets and
pushes `{market_id, best_bid, best_ask, mid, timestamp}` dicts into a
consumer callback. Reconnects automatically with exponential backoff on
drops. In `dry_run` with no API key, simulates realistic mid-price walks
so the bot can still exercise the full pricing + execution pipeline.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import websockets
from websockets.exceptions import ConnectionClosed, WebSocketException

from bot.config import CONFIG, ENV, is_dry_run
from bot.utils.logger import get_logger


log = get_logger(__name__)

WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
UpdateCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


class PolymarketWSClient:
    """WebSocket client with auto-reconnect + dry-run price simulator."""

    def __init__(self, url: str | None = None) -> None:
        self.url = url or WS_URL
        self.last_latency_ms: float = 0.0
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._sim_task: asyncio.Task[None] | None = None
        self._market_ids: list[str] = []
        self._on_update: UpdateCallback | None = None

    async def subscribe(
        self,
        market_ids: list[str],
        on_update: UpdateCallback,
    ) -> None:
        """Start streaming for `market_ids`. Returns immediately; runs as a task."""
        self._market_ids = list(market_ids)
        self._on_update = on_update
        self._stop.clear()

        if self._should_simulate():
            reason = "dry_run" if is_dry_run() else "credentials missing"
            log.info("Polymarket: simulator active (%s) for %d markets",
                     reason, len(self._market_ids))
            self._sim_task = asyncio.create_task(
                self._simulate_loop(), name="polymarket-sim"
            )
        else:
            self._task = asyncio.create_task(self._run(), name="polymarket-ws")

    async def stop(self) -> None:
        self._stop.set()
        for task in (self._task, self._sim_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._task = None
        self._sim_task = None

    def _should_simulate(self) -> bool:
        # Simulate whenever we're in dry_run OR when either leg of the
        # 3-leg CLOB auth is missing (key/secret/passphrase). Public WS
        # market data *technically* doesn't need auth, but if creds are
        # incomplete we'd also fail on placing orders, so keeping one
        # single gate avoids surprises when the user flips mode: live.
        if is_dry_run():
            return True
        return not (
            ENV.get("POLYMARKET_API_KEY")
            and ENV.get("POLYMARKET_API_SECRET")
            and ENV.get("POLYMARKET_API_PASSPHRASE")
        )

    async def _run(self) -> None:
        attempts = 0
        delays = [1, 2, 4, 8, 16, 30]
        while not self._stop.is_set():
            try:
                await self._connect_and_listen()
                attempts = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                delay = delays[min(attempts, len(delays) - 1)]
                log.warning("Polymarket WS disconnected (%s); reconnect in %ds", exc, delay)
                attempts += 1
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                    return
                except asyncio.TimeoutError:
                    continue

    async def _connect_and_listen(self) -> None:
        log.info("Polymarket WS connecting (%d markets)", len(self._market_ids))
        async with websockets.connect(
            self.url, ping_interval=20, ping_timeout=20, close_timeout=5,
        ) as ws:
            await ws.send(json.dumps({
                "type": "market",
                "assets_ids": self._market_ids,
            }))
            log.info("Polymarket WS subscribed")
            async for raw in ws:
                await self._handle_raw(raw)

    async def _handle_raw(self, raw: str | bytes) -> None:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return

        messages = payload if isinstance(payload, list) else [payload]
        for m in messages:
            if not isinstance(m, dict):
                continue
            update = self._parse(m)
            if update is not None:
                await self._emit(update)

    def _parse(self, m: dict[str, Any]) -> dict[str, Any] | None:
        market_id = m.get("asset_id") or m.get("market") or m.get("token_id")
        if not market_id:
            return None

        bids = m.get("bids") or []
        asks = m.get("asks") or []
        best_bid = float(bids[0]["price"]) if bids else None
        best_ask = float(asks[0]["price"]) if asks else None
        if best_bid is None or best_ask is None:
            return None
        mid = (best_bid + best_ask) / 2.0

        ts_raw = m.get("timestamp") or m.get("ts")
        if ts_raw:
            try:
                remote = float(ts_raw) / (1000.0 if float(ts_raw) > 1e12 else 1.0)
                self.last_latency_ms = max(0.0, (time.time() - remote) * 1000)
            except (ValueError, TypeError):
                self.last_latency_ms = 0.0

        return {
            "market_id": market_id,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "mid": mid,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    async def _simulate_loop(self) -> None:
        """Drift each market's mid around 0.50 with small gaussian noise.

        Book width oscillates between ~2 and ~6 cents to mirror real
        Polymarket liquidity dynamics — tight when flow is balanced,
        wider after bigger moves. Without this variation, a bot in
        dry_run either never fills (quote too wide) or always fills
        (quote too tight), neither of which matches reality.
        """
        state: dict[str, dict[str, float]] = {
            mid_id: {"mid": 0.5, "spread": 0.04}
            for mid_id in self._market_ids
        }
        while not self._stop.is_set():
            for market_id, st in state.items():
                shock = random.gauss(0.0, 0.01)
                st["mid"] = max(0.05, min(0.95, st["mid"] + shock))
                # Book width mean-reverts around 0.04, clamped [0.02, 0.08]
                spread_shock = random.gauss(0.0, 0.005)
                st["spread"] = max(0.02, min(0.08, st["spread"] + spread_shock))
                # Pull gently back toward 0.04
                st["spread"] = 0.9 * st["spread"] + 0.1 * 0.04
                half = st["spread"] / 2.0
                best_bid = max(0.01, st["mid"] - half)
                best_ask = min(0.99, st["mid"] + half)
                self.last_latency_ms = random.uniform(20.0, 80.0)
                await self._emit({
                    "market_id": market_id,
                    "best_bid": round(best_bid, 4),
                    "best_ask": round(best_ask, 4),
                    "mid": round(st["mid"], 4),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                })
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=1.0)
                return
            except asyncio.TimeoutError:
                continue

    async def _emit(self, update: dict[str, Any]) -> None:
        if self._on_update is None:
            return
        try:
            result = self._on_update(update)
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:
            log.exception("Polymarket on_update raised: %s", exc)
