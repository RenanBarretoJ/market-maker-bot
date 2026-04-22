"""Kalshi market data poller.

Kalshi doesn't expose a public WebSocket for all endpoints yet, so we
poll the REST API at a steady cadence and normalize each response into
the same `{market_id, best_bid, best_ask, mid, timestamp}` shape the
Polymarket WS produces. Rate limited via `asyncio.Semaphore(10)`.
Without credentials or in dry_run, we fall back to a local simulator.
"""
from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import httpx

from bot.config import ENV, is_dry_run
from bot.utils.logger import get_logger


log = get_logger(__name__)

BASE_URL = "https://trading-api.kalshi.com/trade-api/v2"
UpdateCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


class KalshiPoller:
    """Periodic REST poller matching the `PolymarketWSClient` interface."""

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = base_url or BASE_URL
        self.last_latency_ms: float = 0.0
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._sem = asyncio.Semaphore(10)
        self._tickers: list[str] = []
        self._on_update: UpdateCallback | None = None
        self._interval: float = 0.5
        self._sim_state: dict[str, dict[str, float]] = {}

    async def start(
        self,
        tickers: list[str],
        on_update: UpdateCallback,
        interval: float = 0.5,
    ) -> None:
        self._tickers = list(tickers)
        self._on_update = on_update
        self._interval = max(0.1, float(interval))
        self._stop.clear()
        self._sim_state = {
            t: {"mid": 0.5, "spread": 0.03} for t in self._tickers
        }
        self._task = asyncio.create_task(self._poll_loop(), name="kalshi-poll")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    def _should_simulate(self) -> bool:
        if is_dry_run():
            return True
        # v3 auth needs (api_key_id, private_key_path). Legacy v2
        # (api_key + api_secret) also accepted for back-compat.
        has_v3 = bool(ENV.get("KALSHI_API_KEY_ID") and ENV.get("KALSHI_PRIVATE_KEY_PATH"))
        has_v2 = bool(ENV.get("KALSHI_API_KEY") and ENV.get("KALSHI_API_SECRET"))
        return not (has_v3 or has_v2)

    async def _poll_loop(self) -> None:
        if not self._tickers:
            log.warning("kalshi_poller started with no tickers")
            return

        log.info("kalshi_poller started for %d tickers (interval=%.2fs)",
                 len(self._tickers), self._interval)
        while not self._stop.is_set():
            try:
                await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("kalshi poll cycle failed: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval)
                return
            except asyncio.TimeoutError:
                continue

    async def _poll_once(self) -> None:
        tasks = [self._poll_one(t) for t in self._tickers]
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _poll_one(self, ticker: str) -> None:
        async with self._sem:
            if self._should_simulate():
                update = self._simulate(ticker)
            else:
                update = await self._fetch(ticker)
            if update is not None:
                await self._emit(update)

    def _simulate(self, ticker: str) -> dict[str, Any]:
        st = self._sim_state.setdefault(ticker, {"mid": 0.5, "spread": 0.04})
        st["mid"] = max(0.05, min(0.95, st["mid"] + random.gauss(0.0, 0.01)))
        # Book width mean-reverts around 4c, clamped [2c, 8c] — same as Polymarket sim.
        st["spread"] = max(0.02, min(0.08, st["spread"] + random.gauss(0.0, 0.005)))
        st["spread"] = 0.9 * st["spread"] + 0.1 * 0.04
        half = st["spread"] / 2.0
        self.last_latency_ms = random.uniform(50.0, 120.0)
        return {
            "market_id": ticker,
            "best_bid": round(max(0.01, st["mid"] - half), 4),
            "best_ask": round(min(0.99, st["mid"] + half), 4),
            "mid": round(st["mid"], 4),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    async def _fetch(self, ticker: str) -> dict[str, Any] | None:
        # NOTE: v3 Kalshi auth requires RSA-signing each request with the
        # PEM at KALSHI_PRIVATE_KEY_PATH. The signer is intentionally not
        # wired yet — live Kalshi reads land when mode: live is flipped.
        # For now we fall through to the legacy bearer header which some
        # read-only endpoints still accept.
        legacy_key = ENV.get("KALSHI_API_KEY", "")
        headers = {"Authorization": f"Bearer {legacy_key}"} if legacy_key else {}
        url = f"{self.base_url}/markets/{ticker}/orderbook"
        t0 = time.time()
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                r = await client.get(url, headers=headers)
                self.last_latency_ms = (time.time() - t0) * 1000
                if r.status_code != 200:
                    log.warning("kalshi %s non-200: %s", ticker, r.status_code)
                    return None
                payload = r.json()
        except Exception as exc:
            log.warning("kalshi fetch %s failed: %s", ticker, exc)
            return None

        bids = payload.get("orderbook", {}).get("yes", []) or []
        asks = payload.get("orderbook", {}).get("no", []) or []
        if not bids or not asks:
            return None
        best_bid = float(bids[0][0]) / 100.0   # Kalshi uses cents
        best_ask = 1.0 - float(asks[0][0]) / 100.0
        mid = (best_bid + best_ask) / 2.0
        return {
            "market_id": ticker,
            "best_bid": round(best_bid, 4),
            "best_ask": round(best_ask, 4),
            "mid": round(mid, 4),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    async def _emit(self, update: dict[str, Any]) -> None:
        if self._on_update is None:
            return
        try:
            result = self._on_update(update)
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:
            log.exception("kalshi on_update raised: %s", exc)
