"""Reconciler tests (P0.6).

Uses a scripted ``FakeBroker`` so we can assert state-machine transitions,
idempotent booking, and position-divergence kill-switch behavior without
touching any network.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from bot.execution.broker_adapter import NullBrokerAdapter, OrderStatus
from bot.execution.intent import OrderIntentMeta
from bot.execution.order_router import OrderRouter
from bot.execution.position_tracker import PositionTracker
from bot.execution.reconciler import Reconciler
from bot.risk.kill_switch import KillSwitch
from database.sqlite_db import AsyncSQLiteDB


# ── fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture
async def db(tmp_path: Path):
    d = AsyncSQLiteDB(path=tmp_path / "rec.db")
    await d.init_db()
    yield d
    await d.close()


@dataclass
class FakeBroker:
    """Scripted broker for tests. Maps clordid -> OrderStatus."""

    statuses: dict[str, OrderStatus] = field(default_factory=dict)
    positions: dict[str, dict[str, float]] = field(default_factory=dict)

    async def get_order_status(
        self, *, client_order_id: str, broker_order_id: str | None, platform: str,
    ) -> OrderStatus:
        return self.statuses.get(client_order_id, OrderStatus(state="unknown"))

    async def get_positions(self, platform: str) -> dict[str, float]:
        return dict(self.positions.get(platform, {}))


def _kill_cfg() -> dict:
    return {
        "risk": {
            "max_daily_loss": -200.0,
            "max_total_exposure": 500.0,
            "max_latency_ms": 2000.0,
        }
    }


def _meta(nonce: str = "n1") -> OrderIntentMeta:
    return OrderIntentMeta(
        nonce=nonce, model_prob=None, market_implied_prob=0.5,
        expected_edge_bps=0.0, cost_bps=100.0,
    )


async def _seed_intent(db: AsyncSQLiteDB, *, market_id: str = "m1",
                       side: str = "BID", price: float = 0.50, size: float = 10) -> str:
    router = OrderRouter(db=db)
    orders = await router.place_two_sided(
        market_id=market_id, platform="polymarket",
        bid_price=price, ask_price=price + 0.05, size=size,
        intent_meta=_meta("seed"),
    )
    # Manually flip them to 'unknown' so the reconciler will chase.
    cid = orders[0].client_order_id if side == "BID" else orders[1].client_order_id
    await db.update_order_intent_state(cid, state="unknown")
    return cid


# ── intent resolution ───────────────────────────────────────────────────────

async def test_reconciler_resolves_unknown_to_filled(db):
    cid = await _seed_intent(db, side="BID", price=0.50, size=10)

    pt = PositionTracker()
    broker = FakeBroker()
    broker.statuses[cid] = OrderStatus(
        state="filled", filled_size=10, avg_fill_price=0.50, fee=0.0,
        broker_order_id="bx-1",
    )

    rec = Reconciler(
        db=db, broker=broker, position_tracker=pt,
        kill_switch=None, unknown_min_age_seconds=0,
    )
    report = await rec.tick()

    assert report.resolved_filled == 1
    intent = await db.get_order_intent(cid)
    assert intent["state"] == "filled"
    assert intent["broker_order_id"] == "bx-1"
    assert pt.get_inventory("m1") == 10.0
    trade = await db.get_trade_by_clordid(cid)
    assert trade is not None
    assert trade["client_order_id"] == cid


async def test_reconciler_resolves_unknown_to_rejected(db):
    cid = await _seed_intent(db)
    pt = PositionTracker()
    broker = FakeBroker()
    broker.statuses[cid] = OrderStatus(state="rejected", error="insufficient_funds")

    rec = Reconciler(
        db=db, broker=broker, position_tracker=pt,
        kill_switch=None, unknown_min_age_seconds=0,
    )
    report = await rec.tick()

    assert report.resolved_rejected == 1
    intent = await db.get_order_intent(cid)
    assert intent["state"] == "rejected"
    assert intent["error"] == "insufficient_funds"
    # Rejection must NOT book a trade or move inventory.
    assert pt.get_inventory("m1") == 0.0
    assert await db.get_trade_by_clordid(cid) is None


async def test_reconciler_resolves_unknown_to_cancelled(db):
    cid = await _seed_intent(db)
    pt = PositionTracker()
    broker = FakeBroker()
    broker.statuses[cid] = OrderStatus(state="cancelled")

    rec = Reconciler(
        db=db, broker=broker, position_tracker=pt,
        kill_switch=None, unknown_min_age_seconds=0,
    )
    await rec.tick()

    intent = await db.get_order_intent(cid)
    assert intent["state"] == "cancelled"


async def test_reconciler_idempotent_double_tick_no_double_book(db):
    """Two consecutive ticks for the same filled intent must NOT double-book."""
    cid = await _seed_intent(db, side="BID", price=0.50, size=10)

    pt = PositionTracker()
    broker = FakeBroker()
    broker.statuses[cid] = OrderStatus(
        state="filled", filled_size=10, avg_fill_price=0.50,
    )
    rec = Reconciler(
        db=db, broker=broker, position_tracker=pt,
        kill_switch=None, unknown_min_age_seconds=0,
    )

    await rec.tick()
    inv_after_first = pt.get_inventory("m1")
    await rec.tick()  # second tick — broker still says filled
    inv_after_second = pt.get_inventory("m1")

    assert inv_after_first == inv_after_second == 10.0
    # Only one trade row for this clordid.
    trades = await db.get_recent_trades(n=100)
    assert sum(1 for t in trades if t["client_order_id"] == cid) == 1


async def test_reconciler_skips_pending_intents(db):
    """Intents not yet submitted to the broker must not be chased."""
    router = OrderRouter(db=db)
    orders = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.49, ask_price=0.51, size=5,
        intent_meta=_meta("pending-test"),
    )
    cid = orders[0].client_order_id
    # roll BACK to 'pending' to simulate "not yet submitted"
    await db.update_order_intent_state(cid, state="pending")

    pt = PositionTracker()
    broker = FakeBroker()
    rec = Reconciler(
        db=db, broker=broker, position_tracker=pt,
        kill_switch=None, unknown_min_age_seconds=0,
    )
    report = await rec.tick()
    # 'pending' is filtered out — so the BID intent isn't checked. The ASK
    # is in 'submitted' so it WILL be checked. We just want to assert that
    # 'pending' didn't get bumped.
    intent = await db.get_order_intent(cid)
    assert intent["state"] == "pending"


async def test_reconciler_zero_filled_size_left_as_unknown(db):
    cid = await _seed_intent(db)
    pt = PositionTracker()
    broker = FakeBroker()
    broker.statuses[cid] = OrderStatus(state="filled", filled_size=0, avg_fill_price=0)

    rec = Reconciler(
        db=db, broker=broker, position_tracker=pt,
        kill_switch=None, unknown_min_age_seconds=0,
    )
    report = await rec.tick()

    assert report.still_unknown >= 1
    intent = await db.get_order_intent(cid)
    assert intent["state"] == "unknown"   # untouched


# ── position divergence ─────────────────────────────────────────────────────

async def test_position_divergence_trips_kill_switch(db):
    """Local says +10 long, broker says +5 — divergence > tol => trip."""
    pt = PositionTracker()
    pt.update_fill("m1", "BID", 0.50, 10)  # local: long 10

    # We need at least one intent so the reconciler discovers the platform.
    await _seed_intent(db, market_id="m1", price=0.50, size=10)

    broker = FakeBroker()
    broker.positions["polymarket"] = {"m1": 5.0}  # broker says +5

    ks = KillSwitch(_kill_cfg(), db=db)
    rec = Reconciler(
        db=db, broker=broker, position_tracker=pt,
        kill_switch=ks, unknown_min_age_seconds=0, position_tol=0.5,
    )
    report = await rec.tick()

    assert report.position_divergences == 1
    assert ks.is_active is True
    assert "position_divergence" in ks.reason


async def test_position_within_tolerance_no_trip(db):
    pt = PositionTracker()
    pt.update_fill("m1", "BID", 0.50, 10)
    await _seed_intent(db, market_id="m1", price=0.50, size=10)

    broker = FakeBroker()
    broker.positions["polymarket"] = {"m1": 9.6}  # tiny difference

    ks = KillSwitch(_kill_cfg(), db=db)
    rec = Reconciler(
        db=db, broker=broker, position_tracker=pt,
        kill_switch=ks, unknown_min_age_seconds=0, position_tol=0.5,
    )
    report = await rec.tick()
    assert report.position_divergences == 0
    assert ks.is_active is False


async def test_null_broker_adapter_is_safe_default(db):
    """With no broker info, reconciler must NOT trip anything."""
    cid = await _seed_intent(db)
    pt = PositionTracker()
    pt.update_fill("m1", "BID", 0.50, 10)

    ks = KillSwitch(_kill_cfg(), db=db)
    rec = Reconciler(
        db=db, broker=NullBrokerAdapter(), position_tracker=pt,
        kill_switch=ks, unknown_min_age_seconds=0, position_tol=0.5,
    )
    report = await rec.tick()

    # Null adapter says 'unknown' for orders => still_unknown counts it.
    assert report.resolved_filled == 0
    assert report.position_divergences == 0
    assert ks.is_active is False


# ── lifecycle ───────────────────────────────────────────────────────────────

async def test_reconciler_start_stop_clean(db):
    pt = PositionTracker()
    rec = Reconciler(
        db=db, broker=NullBrokerAdapter(), position_tracker=pt,
        kill_switch=None, interval_seconds=0.05, unknown_min_age_seconds=0,
    )
    await rec.start()
    # let it spin a couple of ticks
    import asyncio
    await asyncio.sleep(0.15)
    await rec.stop()
    # second stop must be a no-op, not raise
    await rec.stop()
