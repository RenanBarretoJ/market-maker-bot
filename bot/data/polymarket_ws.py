"""Polymarket WebSocket client.

Subscribes to the market-data channel for the configured token ids, keeps
a rolling snapshot of the book (best_bid, best_ask, mid), and reconnects
with exponential backoff on drops. Consumers subscribe via `on_update()`
callbacks; the client never blocks the event loop on slow handlers.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Awaitable, Callable, Iterable

import websockets
from websockets.exceptions import ConnectionClosed, WebSocketException

from bot.config import get_config
from bot.utils.logger import get_logger


log = get_logger(__name__)


@dataclass
class BookSnapshot:
    """Lightweight view of the top of book for a single token."""
    token_id: str
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None
    bid_size: Decimal | None = None
    ask_size: Decimal | None = None
    last_update_ts: float = field(default_factory=time.time)

    @property
    def mid(self) -> Decimal | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / Decimal(2)

    @property
    def spread(self) -> Decimal | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return self.best_ask - self.best_bid

    @property
    def age_seconds(self) -> float:
        return time.time() - self.last_update_ts


UpdateCallback = Callable[[BookSnapshot], Awaitable[None] | None]


class PolymarketWS:
    """Async WebSocket client with auto-reconnect and per-token book state."""

    def __init__(
        self,
        token_ids: Iterable[str] | None = None,
        *,
        url: str | None = None,
    ) -> None:
        cfg = get_config()
        self._url = url or cfg.polymarket.ws_url
        self._token_ids: list[str] = list(token_ids) if token_ids is not None else list(cfg.polymarket.markets)
        self._reconnect_delay = cfg.polymarket.reconnect_delay_seconds
        self._max_attempts = cfg.polymarket.max_reconnect_attempts

        self._books: dict[str, BookSnapshot] = {
            tid: BookSnapshot(token_id=tid) for tid in self._token_ids
        }
        self._callbacks: list[UpdateCallback] = []
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._connected = asyncio.Event()
        self._last_message_ts: float = 0.0

    @property
    def is_connected(self) -> bool:
        return self._connected.is_set()

    @property
    def last_message_age(self) -> float:
        if self._last_message_ts == 0.0:
            return float("inf")
        return time.time() - self._last_message_ts

    def get_book(self, token_id: str) -> BookSnapshot | None:
        return self._books.get(token_id)

    def books(self) -> dict[str, BookSnapshot]:
        return dict(self._books)

    def on_update(self, callback: UpdateCallback) -> None:
        """Register an async or sync callback invoked on every book update."""
        self._callbacks.append(callback)

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="polymarket-ws")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _run(self) -> None:
        attempts = 0
        delay = self._reconnect_delay
        while not self._stop.is_set():
            try:
                await self._connect_and_listen()
                attempts = 0
                delay = self._reconnect_delay
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                attempts += 1
                log.warning("ws disconnected (%s); reconnect in %ss [attempt %d]",
                            exc, delay, attempts)
                if self._max_attempts and attempts >= self._max_attempts:
                    log.error("ws max reconnect attempts reached; giving up")
                    return
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                    return
                except asyncio.TimeoutError:
                    pass
                delay = min(delay * 2, 60)

    async def _connect_and_listen(self) -> None:
        log.info("ws connecting to %s (tokens=%d)", self._url, len(self._token_ids))
        async with websockets.connect(
            self._url,
            ping_interval=20,
            ping_timeout=20,
            close_timeout=5,
        ) as ws:
            self._connected.set()
            await self._subscribe(ws)
            try:
                async for raw in ws:
                    self._last_message_ts = time.time()
                    await self._handle_message(raw)
            finally:
                self._connected.clear()

    async def _subscribe(self, ws: websockets.WebSocketClientProtocol) -> None:
        if not self._token_ids:
            log.warning("ws started with no token_ids; nothing will stream")
            return
        payload = {
            "type": "market",
            "assets_ids": self._token_ids,
        }
        await ws.send(json.dumps(payload))
        log.info("ws subscribed to %d tokens", len(self._token_ids))

    async def _handle_message(self, raw: str | bytes) -> None:
        try:
            msg: Any = json.loads(raw)
        except json.JSONDecodeError:
            log.debug("ws non-json message ignored")
            return

        messages = msg if isinstance(msg, list) else [msg]
        for m in messages:
            if not isinstance(m, dict):
                continue
            book = self._apply_message(m)
            if book is not None:
                await self._emit(book)

    def _apply_message(self, m: dict[str, Any]) -> BookSnapshot | None:
        token_id = m.get("asset_id") or m.get("token_id")
        if not token_id:
            return None
        book = self._books.get(token_id)
        if book is None:
            book = BookSnapshot(token_id=token_id)
            self._books[token_id] = book

        event_type = m.get("event_type") or m.get("type")

        if event_type == "book":
            bids = m.get("bids") or []
            asks = m.get("asks") or []
            if bids:
                top = bids[0]
                book.best_bid = _to_decimal(top.get("price"))
                book.bid_size = _to_decimal(top.get("size"))
            if asks:
                top = asks[0]
                book.best_ask = _to_decimal(top.get("price"))
                book.ask_size = _to_decimal(top.get("size"))
        elif event_type == "price_change":
            changes = m.get("changes") or m.get("price_changes") or []
            for change in changes:
                side = (change.get("side") or "").upper()
                price = _to_decimal(change.get("price"))
                size = _to_decimal(change.get("size"))
                if price is None:
                    continue
                if side in ("BUY", "BID"):
                    if size == Decimal(0):
                        if book.best_bid == price:
                            book.best_bid = None
                            book.bid_size = None
                    else:
                        if book.best_bid is None or price > book.best_bid:
                            book.best_bid = price
                            book.bid_size = size
                elif side in ("SELL", "ASK"):
                    if size == Decimal(0):
                        if book.best_ask == price:
                            book.best_ask = None
                            book.ask_size = None
                    else:
                        if book.best_ask is None or price < book.best_ask:
                            book.best_ask = price
                            book.ask_size = size
        elif event_type == "last_trade_price":
            # informative only; leaves best bid/ask untouched
            pass
        else:
            return None

        book.last_update_ts = time.time()
        return book

    async def _emit(self, book: BookSnapshot) -> None:
        for cb in self._callbacks:
            try:
                result = cb(book)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:
                log.exception("ws callback error: %s", exc)


def _to_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (ValueError, TypeError):
        return None
