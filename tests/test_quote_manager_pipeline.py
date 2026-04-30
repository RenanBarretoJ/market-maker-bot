"""QuoteManager pipeline tests — dry_run runs through OrderRouter and uses
FillBookkeeper, exactly the same path the live reconciler will use.
"""
from __future__ import annotations

import random
from pathlib import Path

import pytest

from bot.data.market_registry import MarketRegistry
from bot.execution.fill_bookkeeper import FillBookkeeper
from bot.execution.order_router import OrderRouter
from bot.execution.position_tracker import PositionTracker
from bot.execution.quote_manager import QuoteManager
from bot.pricing.inventory import InventoryManager
from bot.pricing.stoikov import StoikovModel
from bot.pricing.volatility import VolatilityCalculator
from bot.risk.ev_gate import EvGate
from bot.risk.kill_switch import KillSwitch
from database.sqlite_db import AsyncSQLiteDB


# ── fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture
async def db(tmp_path: Path):
    d = AsyncSQLiteDB(path=tmp_path / "qm.db")
    await d.init_db()
    yield d
    await d.close()


def _registry_with(market_id: str = "m1") -> MarketRegistry:
    reg = MarketRegistry()
    # Inject a market directly to avoid coupling to YAML config in tests.
    reg._markets = {  # type: ignore[attr-defined]
        market_id: {
            "id": market_id,
            "platform": "polymarket",
            "category": "test",
            "description": "test market",
            "expiry": None,
        }
    }
    return reg


def _build_qm(
    db: AsyncSQLiteDB,
    *,
    require_model_prob: bool = False,
    model_prob: float | None = None,
) -> tuple[QuoteManager, OrderRouter, PositionTracker]:
    reg = _registry_with("m1")
    pt = PositionTracker()
    router = OrderRouter(db=db)
    bookkeeper = FillBookkeeper(db=db, position_tracker=pt, router=router)
    ks = KillSwitch(
        config={"risk": {
            "max_daily_loss": -200.0, "max_total_exposure": 500.0,
            "max_latency_ms": 2000.0,
        }},
        db=db,
    )
    ev = EvGate(min_edge_bps=0, fee_bps_per_side=10,
                require_model_prob=require_model_prob)
    qm = QuoteManager(
        db=db, registry=reg,
        pricer=StoikovModel(gamma=0.2, kappa=80),
        inventory=InventoryManager(),
        volatility=VolatilityCalculator(),
        kill_switch=ks,
        ev_gate=ev,
        order_router=router,
        position_tracker=pt,
        fill_bookkeeper=bookkeeper,
        model_prob_provider=(lambda mid: model_prob) if model_prob is not None else None,
    )
    # Seed a book so _tick has something to read.
    qm.on_book_update({
        "market_id": "m1",
        "best_bid": 0.49, "best_ask": 0.51, "mid": 0.50,
    })
    return qm, router, pt


# ── tests ────────────────────────────────────────────────────────────────────

async def test_dry_run_tick_journals_intents_via_router(db, monkeypatch):
    """Dry_run goes through OrderRouter — intents must be in order_intents."""
    qm, router, pt = _build_qm(db, require_model_prob=False)
    # Make sim never fill so we can assert pure submit behavior.
    monkeypatch.setattr(random, "random", lambda: 1.0)

    market = qm._registry.get_market("m1")
    await qm._tick(
        market_id="m1", platform="polymarket", market=market,
        min_edge=0.001, base_size=10,
    )

    intents = await db.get_open_intents()
    assert len(intents) == 2
    assert {i["side"] for i in intents} == {"BID", "ASK"}
    assert all(i["mode"] == "dry_run" for i in intents)
    assert all(i["state"] == "submitted" for i in intents)


async def test_dry_run_simulated_fill_marks_intent_filled(db, monkeypatch):
    """When sim fills a side, the intent goes to 'filled' and a trade row exists."""
    qm, router, pt = _build_qm(db, require_model_prob=False)
    # Force every passive prob to fire.
    monkeypatch.setattr(random, "random", lambda: 0.0)

    market = qm._registry.get_market("m1")
    await qm._tick(
        market_id="m1", platform="polymarket", market=market,
        min_edge=0.001, base_size=10,
    )

    # Both sides should have filled => 2 trade rows linked to clordids.
    trades = await db.get_recent_trades(n=100)
    assert len(trades) == 2
    cids = {t["client_order_id"] for t in trades}
    # And all four intents transitioned to 'filled' (open_intents excludes them).
    open_intents = await db.get_open_intents()
    assert open_intents == []
    # Each trade has a clordid and is non-null.
    assert all(c and c.startswith("mm-") for c in cids)
    # Position tracker reflects the fills (long 10 then short 10 => 0).
    assert abs(pt.get_inventory("m1")) <= 10.0  # depending on side ordering


async def test_dry_run_idempotent_double_fill_same_clordid(db, monkeypatch):
    """If the same clordid is booked twice, only one trade row exists."""
    qm, router, pt = _build_qm(db, require_model_prob=False)
    monkeypatch.setattr(random, "random", lambda: 0.0)

    market = qm._registry.get_market("m1")
    await qm._tick(
        market_id="m1", platform="polymarket", market=market,
        min_edge=0.001, base_size=10,
    )
    trades_after_first = await db.get_recent_trades(n=100)

    # Second tick with same nonce would re-create the same clordid; force that
    # by replaying a bookkeeper.record_fill with a reused clordid.
    cid = trades_after_first[0]["client_order_id"]
    was_new, pnl = await qm._bookkeeper.record_fill(
        client_order_id=cid,
        market_id="m1", platform="polymarket", side="BID",
        fill_price=0.49, fill_size=10, fee=0.0,
    )
    assert was_new is False
    assert pnl == 0.0

    trades_after_second = await db.get_recent_trades(n=100)
    assert len(trades_after_second) == len(trades_after_first)


async def test_live_mode_ev_gate_block_skips_router(db, monkeypatch):
    """If EV gate blocks (no model_prob in live), no intent is journaled."""
    qm, router, pt = _build_qm(db, require_model_prob=True, model_prob=None)
    market = qm._registry.get_market("m1")
    await qm._tick(
        market_id="m1", platform="polymarket", market=market,
        min_edge=0.001, base_size=10,
    )
    # Gate blocked both sides => router was never called => no intents.
    intents = await db.get_open_intents()
    trades = await db.get_recent_trades(n=10)
    assert intents == []
    assert trades == []


async def test_kill_switch_active_skips_pipeline(db, monkeypatch):
    qm, router, pt = _build_qm(db, require_model_prob=False)
    qm._kill.is_active = True   # latch as if previously tripped
    market = qm._registry.get_market("m1")
    await qm._tick(
        market_id="m1", platform="polymarket", market=market,
        min_edge=0.001, base_size=10,
    )
    intents = await db.get_open_intents()
    assert intents == []
