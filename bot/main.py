"""Bot entrypoint.

Wires every Phase-1 component together and runs them under a single
event loop via `asyncio.gather`:

    - `PolymarketWS`          — streams order-book updates.
    - `VolatilityEstimator`   — learns sigma per token.
    - `StoikovPricer`         — derives bid/ask quotes from mid/sigma/inv.
    - `InventoryManager`      — shapes size around the target inventory.
    - `KillSwitch`            — blocks trading when limits are breached.
    - `QuoteManager`          — glues them into the quoting loop.
    - `SQLiteDB`              — persists every intent/event for the dashboard.

Default mode is `dry_run`: nothing is submitted to Polymarket. Flip
`mode: live` in `config.yaml` only once Phase 2 wiring is in place.
"""
from __future__ import annotations

import asyncio
import signal
import sys
from contextlib import suppress

from bot.config import get_config
from bot.data.polymarket_ws import PolymarketWS
from bot.execution.quote_manager import QuoteManager
from bot.pricing.inventory import InventoryManager
from bot.pricing.stoikov import StoikovPricer
from bot.pricing.volatility import VolatilityEstimator
from bot.risk.kill_switch import KillSwitch
from bot.utils.logger import get_logger
from database.sqlite_db import SQLiteDB


log = get_logger(__name__)


async def run() -> None:
    cfg = get_config()
    log.info("starting market-maker-bot | mode=%s | markets=%d",
             cfg.mode, len(cfg.polymarket.markets))

    db = SQLiteDB()
    await db.connect()

    ws = PolymarketWS()
    pricer = StoikovPricer()
    inv = InventoryManager()
    vol = VolatilityEstimator()
    kill = KillSwitch(db=db)
    qm = QuoteManager(
        ws=ws,
        pricer=pricer,
        inventory_mgr=inv,
        volatility=vol,
        kill_switch=kill,
        db=db,
    )

    stop_event = asyncio.Event()

    def _request_stop(signame: str) -> None:
        log.warning("received %s; stopping...", signame)
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in _graceful_signals():
        with suppress(NotImplementedError):  # Windows lacks add_signal_handler
            loop.add_signal_handler(sig, _request_stop, sig.name)

    await ws.start()
    await qm.start()

    try:
        await stop_event.wait()
    finally:
        log.info("shutting down")
        await qm.stop()
        await ws.stop()
        await db.close()
        log.info("shutdown complete")


def _graceful_signals() -> list[signal.Signals]:
    sigs: list[signal.Signals] = [signal.SIGINT, signal.SIGTERM]
    return sigs


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        log.info("interrupted by user")
        sys.exit(0)


if __name__ == "__main__":
    main()
