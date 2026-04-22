"""Quote manager: the bot's hot loop.

Every `quote_refresh_seconds` it:

    1. Pulls the latest book snapshot for each configured token.
    2. Feeds the mid into the volatility estimator and the Stoikov pricer.
    3. Biases quotes by current inventory (skew + safe sizing).
    4. Asks the kill switch whether it is allowed to trade.
    5. In `dry_run` mode: logs and persists an "intended" quote to SQLite.
       In `live` mode: (Phase 2) submits/cancels orders against Polymarket.

Never call this module directly — it is composed by `main.py` along with
the WebSocket client, volatility estimator, and risk module.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Iterable

from bot.config import Config, get_config
from bot.data.polymarket_ws import BookSnapshot, PolymarketWS
from bot.pricing.inventory import InventoryManager, InventorySizing
from bot.pricing.stoikov import Quote, StoikovPricer
from bot.pricing.volatility import VolatilityEstimator
from bot.risk.kill_switch import KillSwitch
from bot.utils.logger import get_logger
from database.sqlite_db import MarketStateRecord, SQLiteDB


log = get_logger(__name__)


@dataclass
class Position:
    """In-memory inventory state per token. Synced from fills (Phase 2)."""
    token_id: str
    size: Decimal = Decimal("0")
    avg_price: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")

    @property
    def unrealized_pnl(self) -> Decimal:
        return Decimal("0")  # placeholder; Phase 2 will plug the live mark


@dataclass
class QuoteIntent:
    """The quote QuoteManager *wants* to place for a token this tick."""
    token_id: str
    mid: Decimal
    sigma: Decimal
    bid: Decimal
    ask: Decimal
    bid_size: Decimal
    ask_size: Decimal
    inventory: Decimal
    blocked: bool = False
    block_reason: str = ""
    created_ts: float = field(default_factory=time.time)

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid


class QuoteManager:
    """Orchestrates the pricing -> risk -> execution pipeline."""

    def __init__(
        self,
        *,
        ws: PolymarketWS,
        pricer: StoikovPricer,
        inventory_mgr: InventoryManager,
        volatility: VolatilityEstimator,
        kill_switch: KillSwitch,
        db: SQLiteDB,
        config: Config | None = None,
    ) -> None:
        self._ws = ws
        self._pricer = pricer
        self._inv = inventory_mgr
        self._vol = volatility
        self._kill = kill_switch
        self._db = db
        self._cfg = config or get_config()
        self._positions: dict[str, Position] = {}
        self._last_intents: dict[str, QuoteIntent] = {}
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def position(self, token_id: str) -> Position:
        pos = self._positions.get(token_id)
        if pos is None:
            pos = Position(token_id=token_id)
            self._positions[token_id] = pos
        return pos

    def intents(self) -> dict[str, QuoteIntent]:
        return dict(self._last_intents)

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="quote-manager")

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
        refresh = self._cfg.bot.quote_refresh_seconds
        log.info("quote manager started: mode=%s refresh=%.2fs", self._cfg.mode, refresh)
        while not self._stop.is_set():
            try:
                await self._tick(self._ws.books().values())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("tick failed: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=refresh)
                return
            except asyncio.TimeoutError:
                continue

    async def _tick(self, books: Iterable[BookSnapshot]) -> None:
        for book in books:
            await self._process_book(book)

    async def _process_book(self, book: BookSnapshot) -> None:
        mid = book.mid
        if mid is None:
            return

        sigma = self._vol.update(book.token_id, mid)

        pos = self.position(book.token_id)
        quote: Quote = self._pricer.compute_quotes(
            mid=mid,
            inventory=pos.size,
            sigma=sigma,
        )
        sizing: InventorySizing = self._inv.sizing(pos.size)

        intent = QuoteIntent(
            token_id=book.token_id,
            mid=mid,
            sigma=sigma,
            bid=quote.bid,
            ask=quote.ask,
            bid_size=sizing.bid_size,
            ask_size=sizing.ask_size,
            inventory=pos.size,
        )

        latency_ms = book.age_seconds * 1000
        risk = await self._kill.evaluate(
            realized_pnl=pos.realized_pnl,
            inventory_usd=pos.size * mid,
            latency_ms=latency_ms,
        )
        if not risk.ok:
            intent.blocked = True
            intent.block_reason = ",".join(risk.breached)

        self._last_intents[book.token_id] = intent
        await self._persist(intent, quote)
        self._emit(intent, quote)

        if intent.blocked:
            return  # Phase 2: cancel any live orders here
        if self._cfg.is_dry_run:
            return  # Phase 2: submit orders here otherwise

    async def _persist(self, intent: QuoteIntent, quote: Quote) -> None:
        await self._db.insert_market_state(MarketStateRecord(
            market_id=intent.token_id,
            token_id=intent.token_id,
            mid=intent.mid,
            best_bid=None,
            best_ask=None,
            sigma=intent.sigma,
            inventory=intent.inventory,
            bid_quote=intent.bid,
            ask_quote=intent.ask,
            spread=quote.spread,
        ))

    def _emit(self, intent: QuoteIntent, quote: Quote) -> None:
        tag = "BLOCKED" if intent.blocked else ("DRY" if self._cfg.is_dry_run else "LIVE")
        log.info(
            "[%s] %s mid=%s sigma=%s res=%s bid=%s/%s ask=%s/%s inv=%s%s",
            tag,
            intent.token_id[:10],
            _fmt(intent.mid),
            _fmt(intent.sigma),
            _fmt(quote.reservation),
            _fmt(intent.bid),
            _fmt(intent.bid_size),
            _fmt(intent.ask),
            _fmt(intent.ask_size),
            _fmt(intent.inventory),
            f" reason={intent.block_reason}" if intent.blocked else "",
        )


def _fmt(value: Decimal) -> str:
    return f"{value:.4f}" if isinstance(value, Decimal) else str(value)
