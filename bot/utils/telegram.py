"""Telegram alerter.

Light wrapper over Bot API: `CRITICAL` and `WARNING` messages are sent
immediately, `INFO` accumulates in a local buffer and is flushed in one
batched message every `batch_interval_minutes`. If the token or chat_id
is missing, we degrade to logging only — the bot must never crash
because Telegram is down.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from bot.config import CONFIG, ENV
from bot.utils.logger import get_logger


log = get_logger(__name__)


class TelegramAlerter:
    """Batches INFO messages, streams CRITICAL/WARNING immediately."""

    def __init__(self) -> None:
        self._token = ENV.get("TELEGRAM_BOT_TOKEN", "")
        self._chat_id = ENV.get("TELEGRAM_CHAT_ID", "")
        tg_cfg = CONFIG.get("telegram", {})
        self._batch_minutes = float(tg_cfg.get("batch_interval_minutes", 5))
        self._enabled = bool(self._token and self._chat_id)
        self._buffer: list[str] = []
        self._lock = asyncio.Lock()
        self._flush_task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._last_flush = time.time()

    def is_enabled(self) -> bool:
        return self._enabled

    async def start(self) -> None:
        if not self._enabled or self._flush_task is not None:
            return
        self._stop.clear()
        self._flush_task = asyncio.create_task(self._flush_loop(), name="tg-flush")

    async def stop(self) -> None:
        self._stop.set()
        if self._flush_task is not None:
            self._flush_task.cancel()
            try:
                await self._flush_task
            except (asyncio.CancelledError, Exception):
                pass
            self._flush_task = None
        await self._flush_now()

    async def send(self, message: str, priority: str = "INFO") -> None:
        priority = priority.upper()
        if not self._enabled:
            log.info("[tg:%s] %s", priority, message)
            return

        if priority in ("CRITICAL", "WARNING"):
            await self._send_direct(message)
            return

        async with self._lock:
            self._buffer.append(message)

    async def _flush_loop(self) -> None:
        interval = max(10.0, self._batch_minutes * 60)
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
                return
            except asyncio.TimeoutError:
                await self._flush_now()

    async def _flush_now(self) -> None:
        async with self._lock:
            if not self._buffer:
                return
            batch = self._buffer[:]
            self._buffer.clear()
        text = "\n".join(batch)
        await self._send_direct(text)
        self._last_flush = time.time()

    async def _send_direct(self, message: str) -> None:
        if not self._enabled:
            log.info("[tg:OFF] %s", message)
            return
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        payload: dict[str, Any] = {"chat_id": self._chat_id, "text": message}
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.post(url, json=payload)
                if r.status_code != 200:
                    log.warning("telegram send non-200: %s %s", r.status_code, r.text[:200])
        except Exception as exc:
            # Never let telegram failures bubble up.
            log.warning("telegram send failed: %s", exc)
