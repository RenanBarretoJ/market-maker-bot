"""Bot entrypoint.

Wires every Phase-1 component together, opens the SQLite store, starts
the market-data stream and spins up one `QuoteManager.run(market_id)`
task per configured market under `asyncio.gather`. Prints a startup
banner, runs a health-check every 30s, and drains gracefully on CTRL+C.

Phase 2 adds `OrderRouter`, `PositionTracker`, `EventGuard`, `Telegram`
to the constructor arguments. Phase 3 adds `SyncManager` +
`WSBroadcaster`. They are passed in here as they come online; all are
optional so the bot keeps running even if a component is disabled.
"""
from __future__ import annotations

import asyncio
import signal
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

# Make `python bot/main.py` runnable from any cwd.
_THIS = Path(__file__).resolve()
sys.path.insert(0, str(_THIS.parent.parent))

# Windows cp1252 can't encode box-drawing characters — force UTF-8 here
# so the startup banner and log lines render correctly.
with suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8")
with suppress(Exception):
    sys.stderr.reconfigure(encoding="utf-8")

from datetime import datetime                                # noqa: E402
from bot.analysis.markout_recorder import MarkoutRecorder    # noqa: E402
from bot.config import (                                     # noqa: E402
    CONFIG, ENV, PROJECT_ROOT, is_live_mode, mode, mode_diagnostic,
)
from bot.data.kalshi_poller import KalshiPoller              # noqa: E402
from bot.data.market_registry import MarketRegistry          # noqa: E402
from bot.data.news_monitor import NewsMonitor                # noqa: E402
from bot.data.polymarket_ws import PolymarketWSClient        # noqa: E402
from bot.execution.broker_adapter import NullBrokerAdapter   # noqa: E402
from bot.execution.fill_bookkeeper import FillBookkeeper     # noqa: E402
from bot.execution.order_router import OrderRouter           # noqa: E402
from bot.execution.position_tracker import PositionTracker   # noqa: E402
from bot.execution.quote_manager import QuoteManager         # noqa: E402
from bot.execution.reconciler import Reconciler              # noqa: E402
from bot.pricing.inventory import InventoryManager           # noqa: E402
from bot.pricing.stoikov import StoikovModel                 # noqa: E402
from bot.pricing.volatility import VolatilityCalculator      # noqa: E402
from bot.risk.event_guard import EventGuard                  # noqa: E402
from bot.risk.kill_switch import KillSwitch                  # noqa: E402
from bot.risk.macro_calendar import MacroCalendar            # noqa: E402
from bot.utils.logger import get_logger, install_secret_filter  # noqa: E402
from bot.utils.telegram import TelegramAlerter               # noqa: E402
from database.sqlite_db import AsyncSQLiteDB                 # noqa: E402
from database.supabase_client import SupabaseClient          # noqa: E402
from database.sync_manager import SyncManager                # noqa: E402


log = get_logger(__name__)


class Bot:
    """Composition root. Holds every runtime component + the event loop state."""

    def __init__(self) -> None:
        self.db = AsyncSQLiteDB()
        self.registry = MarketRegistry()
        self.pricer = StoikovModel(
            gamma=float(CONFIG["pricing"]["gamma"]),
            kappa=float(CONFIG["pricing"]["kappa"]),
        )
        self.inventory = InventoryManager()
        self.volatility = VolatilityCalculator()
        self.position_tracker = PositionTracker()
        self.order_router = OrderRouter(db=self.db, registry=self.registry)
        self.telegram = TelegramAlerter()
        self.kill_switch = KillSwitch(db=self.db)
        self.kill_switch.bind(order_router=self.order_router, telegram=self.telegram)

        # Single FillBookkeeper instance shared by QuoteManager (sim path)
        # and Reconciler (live path). Same code books both kinds of fills,
        # so dry_run exercises the live execution surface.
        self.fill_bookkeeper = FillBookkeeper(
            db=self.db,
            position_tracker=self.position_tracker,
            router=self.order_router,
        )

        # Reconciler runs against a broker adapter. Until live broker code
        # is plugged in, we use NullBrokerAdapter — the reconciler runs but
        # no-ops every tick.
        self.broker_adapter = NullBrokerAdapter()
        self.reconciler = Reconciler(
            db=self.db,
            broker=self.broker_adapter,
            position_tracker=self.position_tracker,
            kill_switch=self.kill_switch,
            telegram=self.telegram,
            fill_bookkeeper=self.fill_bookkeeper,
            order_router=self.order_router,
            interval_seconds=float(
                CONFIG.get("execution", {}).get("reconcile_interval_seconds", 60.0)
            ),
        )

        self.macro_calendar = MacroCalendar(CONFIG.get("macro_calendar"))
        self.news_monitor = NewsMonitor(event_guard=None, telegram=self.telegram)
        self.event_guard = EventGuard(
            self.registry, db=self.db,
            macro_calendar=self.macro_calendar,
            news_monitor=self.news_monitor,
        )
        self.news_monitor._guard = self.event_guard  # late-bind the back ref

        self.ws = PolymarketWSClient()
        self.kalshi = KalshiPoller()

        self.supabase = SupabaseClient()
        self.sync_manager = SyncManager(self.db, self.supabase)
        self.markout_recorder = MarkoutRecorder(self.db)
        self.broadcaster = None  # wired in attach_dashboard()
        self.dashboard_server: Any = None  # uvicorn.Server handle

        self.quote_manager: QuoteManager | None = None
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []

    def _print_banner(self) -> None:
        markets = [m["id"] for m in self.registry.get_all_markets()]
        diag = mode_diagnostic()
        line = "═" * 60
        if is_live_mode():
            print(
                f"\n{line}\n"
                f"  ⚠️  LIVE MODE — REAL MONEY AT RISK  ⚠️\n"
                f"{line}\n"
                f"  Mercados: {', '.join(markets) or '(nenhum)'}\n"
                f"  Capital configurado: ${CONFIG['risk']['max_total_exposure']:.0f}\n"
                f"{line}\n"
            )
        else:
            print(
                f"\n{line}\n"
                f"  MARKET MAKER BOT — DRY-RUN (sem ordens reais)\n"
                f"  yaml={diag['yaml']} env={diag['env']} "
                f"flag={diag['flag_file']} ack={diag['ack_ok']}\n"
                f"  missing={diag['missing'] or 'none — fully armed'}\n"
                f"  Mercados: {', '.join(markets) or '(nenhum)'}\n"
                f"  Capital configurado: ${CONFIG['risk']['max_total_exposure']:.0f}\n"
                f"{line}\n"
            )

    async def start(self) -> None:
        self._print_banner()
        await self.db.init_db()

        # ── State rehydration (P0.4) ──────────────────────────────────────
        # Replay trades to reconstruct ledgers; reload kill-switch latch so
        # a restart cannot 'forget' a previous trip.
        replayed = await self.position_tracker.load_from_db(self.db)
        log.info("position tracker rehydrated from %d trades", replayed)
        await self.kill_switch.load()

        # Housekeeping — record boot mode + timestamp.
        await self.db.state_set("last_restart", datetime.utcnow().isoformat())
        await self.db.state_set("execution_mode", mode())

        # Refresh the secret filter against the just-loaded ENV (in case
        # logger was imported before .env was available).
        install_secret_filter(list(ENV.values()))

        await self.telegram.start()
        await self.sync_manager.start()
        await self.markout_recorder.start()
        await self.reconciler.start()

        # Wire dashboard broadcaster + start uvicorn in-process so the user
        # only has to run `python bot/main.py`. Running in the same process
        # means the WebSocket broadcaster fires real-time events to the
        # dashboard without any IPC plumbing.
        dash_cfg = CONFIG.get("dashboard") or {}
        if dash_cfg.get("enabled", True):
            try:
                from dashboard.backend.main import app as dashboard_app
                from dashboard.backend.main import attach_bot, get_broadcaster
                attach_bot(self)
                self.broadcaster = get_broadcaster()
                host = str(dash_cfg.get("host", "127.0.0.1"))
                port = int(dash_cfg.get("port", 8080))
                await self._start_dashboard_server(dashboard_app, host, port)
                log.info("dashboard up → http://%s:%d", host, port)
            except Exception as exc:  # pragma: no cover - dashboard optional
                log.warning("dashboard backend not attached: %s", exc)

        markets = [m["id"] for m in self.registry.get_all_markets()]
        await self.telegram.send(
            f"🟢 Bot iniciado | Mercados: {', '.join(markets) or '(nenhum)'} | "
            f"Modo: {mode()}",
            priority="WARNING",
        )

        self.quote_manager = QuoteManager(
            db=self.db,
            registry=self.registry,
            pricer=self.pricer,
            inventory=self.inventory,
            volatility=self.volatility,
            fill_bookkeeper=self.fill_bookkeeper,
            kill_switch=self.kill_switch,
            order_router=self.order_router,
            position_tracker=self.position_tracker,
            event_guard=self.event_guard,
            telegram=self.telegram,
            broadcaster=self.broadcaster,
        )

        polymarket_markets = [
            m["id"] for m in self.registry.get_all_markets()
            if m["platform"] == "polymarket"
        ]
        kalshi_markets = [
            m["id"] for m in self.registry.get_all_markets()
            if m["platform"] == "kalshi"
        ]
        await self.ws.subscribe(polymarket_markets, self.quote_manager.on_book_update)
        if kalshi_markets:
            await self.kalshi.start(
                kalshi_markets, self.quote_manager.on_book_update, interval=0.5,
            )
        await self.news_monitor.start()

        if self.macro_calendar.is_enabled():
            hrs = self.macro_calendar.hours_to_next_event("fed_markets")
            if hrs != float("inf"):
                log.info("MacroCalendar: próximo FOMC em %.1f horas", hrs)

        for market in self.registry.get_all_markets():
            self._tasks.append(asyncio.create_task(
                self.quote_manager.run(market["id"]),
                name=f"quote-{market['id']}",
            ))

        self._tasks.append(asyncio.create_task(self._health_loop(), name="health"))

        log.info("bot ready — %d quote loops active (polymarket=%d, kalshi=%d)",
                 len(polymarket_markets) + len(kalshi_markets),
                 len(polymarket_markets), len(kalshi_markets))

    async def _start_dashboard_server(self, app: Any, host: str, port: int) -> None:
        """Launch uvicorn as an asyncio task bound to our event loop."""
        import uvicorn
        config = uvicorn.Config(
            app, host=host, port=port,
            log_level="warning",   # bot log already handles INFO
            access_log=False,
            lifespan="on",
        )
        self.dashboard_server = uvicorn.Server(config)
        # `serve()` is async; park it as a task so main.start() stays non-blocking.
        self._tasks.append(asyncio.create_task(
            self.dashboard_server.serve(), name="dashboard-uvicorn",
        ))

    async def _health_loop(self) -> None:
        while not self._stop.is_set():
            try:
                today = await self.db.get_daily_pnl()
                fills = sum(self.quote_manager.all_fill_rates().values()) \
                    if self.quote_manager else 0
                ks = "ON" if self.kill_switch.is_active else "OFF"
                log.info(
                    "STATUS 30s | PnL dia: $%.2f | trades: %d | kill_switch: %s | "
                    "ws_latency: %.0fms",
                    float(today.get("realized_pnl") or 0.0),
                    int(today.get("num_trades") or 0),
                    ks,
                    self.ws.last_latency_ms,
                )
                _ = fills  # (kept for future aggregation)
            except Exception as exc:
                log.exception("health loop error: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=30)
                return
            except asyncio.TimeoutError:
                continue

    async def wait(self) -> None:
        await self._stop.wait()

    async def stop(self) -> None:
        log.info("shutting down")
        self._stop.set()
        if self.dashboard_server is not None:
            self.dashboard_server.should_exit = True
        if self.quote_manager is not None:
            await self.quote_manager.stop()
        await self.ws.stop()
        await self.kalshi.stop()
        await self.news_monitor.stop()
        await self.markout_recorder.stop()
        await self.reconciler.stop()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with suppress(asyncio.CancelledError, Exception):
                await t
        with suppress(Exception):
            await self.order_router.cancel_all_orders()
        if self.sync_manager is not None:
            with suppress(Exception):
                await self.sync_manager.force_sync()
            with suppress(Exception):
                await self.sync_manager.stop()
        daily = await self.db.get_daily_pnl()
        await self.telegram.send(
            f"🔴 Bot parado | PnL final: ${float(daily.get('realized_pnl') or 0):.2f} | "
            f"Trades: {int(daily.get('num_trades') or 0)}",
            priority="WARNING",
        )
        await self.telegram.stop()
        await self.db.close()
        log.info("shutdown complete")


async def _main() -> None:
    bot = Bot()
    stop_requested = asyncio.Event()

    def _request_stop(signame: str) -> None:
        log.warning("received %s; stopping...", signame)
        stop_requested.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):  # Windows
            loop.add_signal_handler(sig, _request_stop, sig.name)

    await bot.start()
    try:
        await stop_requested.wait()
    finally:
        await bot.stop()


def main() -> None:
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
