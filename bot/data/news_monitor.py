"""News monitor.

Polls NewsAPI on a slow cadence, matches headlines against per-category
keyword lists, and when a hit fires it puts the corresponding market
category into a short "cooldown" used by `EventGuard.is_cooling_down`
and `get_spread_multiplier`. A 5-minute cooldown per keyword prevents
the same headline from triggering repeatedly inside the API's cache.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

import httpx

from bot.config import CONFIG, ENV
from bot.utils.logger import get_logger


log = get_logger(__name__)


KEYWORDS: dict[str, list[str]] = {
    "btc_markets": ["Bitcoin", "BTC", "crypto crash", "SEC Bitcoin"],
    "eth_markets": ["Ethereum", "ETH"],
    "fed_markets": ["Federal Reserve", "FOMC", "interest rate"],
    "global": ["nuclear", "market crash", "black swan"],
}

# Allow a market's category (e.g. "btc_15min") to resolve to a keyword bucket.
CATEGORY_TO_BUCKET: dict[str, str] = {
    "btc_15min": "btc_markets",
    "btc_5min": "btc_markets",
    "btc_1h": "btc_markets",
    "eth_15min": "eth_markets",
    "eth_5min": "eth_markets",
    "fed": "fed_markets",
}


class NewsMonitor:
    """Keyword-triggered cooldown signal consumed by EventGuard."""

    def __init__(self, event_guard: Any = None, telegram: Any = None) -> None:
        self._guard = event_guard
        self._telegram = telegram
        self._cfg = CONFIG.get("news", {}) or {}
        self._enabled = bool(self._cfg.get("enabled"))
        self._api_key = ENV.get("NEWSAPI_KEY", "")
        self._interval = float(self._cfg.get("check_interval_seconds", 60))
        self._pause_seconds = float(CONFIG["risk"].get("news_pause_seconds", 60))

        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._cooldowns: dict[str, float] = {}          # bucket -> resume_ts
        self._keyword_cooldowns: dict[str, float] = {}  # keyword -> resume_ts

    def is_cooling_down(self, category: str | None) -> bool:
        if not category:
            return False
        bucket = CATEGORY_TO_BUCKET.get(category, None)
        for key in (category, bucket, "global"):
            if not key:
                continue
            resume_at = self._cooldowns.get(key, 0.0)
            if resume_at > time.time():
                return True
        return False

    def trip(self, bucket: str, keyword: str) -> None:
        """Public entry to force a cooldown (used by tests)."""
        now = time.time()
        self._cooldowns[bucket] = now + self._pause_seconds
        self._keyword_cooldowns[keyword] = now + 5 * 60  # 5min anti-spam
        log.warning("news_monitor: cooldown %s (%s) for %.0fs",
                    bucket, keyword, self._pause_seconds)
        if self._guard is not None:
            # Pause every market in this bucket via category match.
            try:
                for category, b in CATEGORY_TO_BUCKET.items():
                    if b == bucket:
                        self._guard.pause_all(
                            seconds=self._pause_seconds,
                            reason=f"news:{keyword}",
                        )
                        break
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("news pause_all failed: %s", exc)

    async def start(self) -> None:
        if self._task is not None:
            return
        if not self._enabled:
            log.info("news monitor disabled (news.enabled=false)")
            return
        if not self._api_key:
            log.info("news monitor: NEWSAPI_KEY missing, skipping silently")
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="news-monitor")
        log.info("NewsMonitor ativo (check a cada %.0fs)", self._interval)

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self._check_news()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("news check failed: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval)
                return
            except asyncio.TimeoutError:
                continue

    async def _check_news(self) -> None:
        url = "https://newsapi.org/v2/top-headlines"
        params = {"language": "en", "pageSize": 50, "apiKey": self._api_key}
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(url, params=params)
                if r.status_code != 200:
                    log.warning("newsapi non-200: %s", r.status_code)
                    return
                payload = r.json()
        except Exception as exc:
            log.warning("newsapi fetch failed: %s", exc)
            return

        articles = payload.get("articles") or []
        for art in articles:
            title = (art.get("title") or "") + " " + (art.get("description") or "")
            self._match_and_trip(title)

    def _match_and_trip(self, text: str) -> None:
        text_l = text.lower()
        now = time.time()
        for bucket, keywords in KEYWORDS.items():
            for kw in keywords:
                if kw.lower() not in text_l:
                    continue
                if self._keyword_cooldowns.get(kw, 0.0) > now:
                    continue  # anti-spam
                self.trip(bucket, kw)
                if self._telegram is not None:
                    try:
                        asyncio.create_task(self._telegram.send(
                            f"📰 News cooldown: '{kw}' => pausando {bucket} por "
                            f"{int(self._pause_seconds)}s",
                            priority="WARNING",
                        ))
                    except RuntimeError:
                        pass
                break
