"""Cancel-ack tests (P1.1).

Live cancel is no longer 'best-effort'. If the broker call fails, the
order MUST stay in `_open` and its intent transitions to 'unknown' so
the reconciler can resolve it from broker truth.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import bot.execution.order_router as router_mod
from bot.execution.broker_adapter import OrderStatus
from bot.execution.intent import OrderIntentMeta
from bot.execution.order_router import OrderRouter, OpenOrder
from bot.execution.position_tracker import PositionTracker
from bot.execution.reconciler import Reconciler
from database.sqlite_db import AsyncSQLiteDB


# ── helpers ──────────────────────────────────────────────────────────────────

@pytest.fixture
async def db(tmp_path: Path):
    d = AsyncSQLiteDB(path=tmp_path / "ck.db")
    await d.init_db()
    yield d
    await d.close()


def _meta(nonce: str = "n1") -> OrderIntentMeta:
    return OrderIntentMeta(
        nonce=nonce, model_prob=None, market_implied_prob=0.5,
        expected_edge_bps=0, cost_bps=100,
    )


class _LiveRouter(OrderRouter):
    """Test subclass that fakes credentials and a swappable live path."""

    def __init__(self, *, db, registry=None,
                 cancel_should_fail: bool = False) -> None:
        super().__init__(db=db, registry=registry)
        self.cancel_should_fail = cancel_should_fail
        self.cancel_calls = 0

    def _has_credentials(self, platform: str) -> bool:
        return True

    async def _submit_live(self, cid, platform, market_id, side, price, size):
        return f"broker-{cid[-8:]}"

    async def _submit_live_cancel(self, order: OpenOrder) -> None:
        self.cancel_calls += 1
        if self.cancel_should_fail:
            raise RuntimeError("simulated broker timeout on cancel")


@pytest.fixture
def force_live(monkeypatch):
    """Force the router to think we're in live mode."""
    monkeypatch.setattr(router_mod, "is_dry_run", lambda: False)
    monkeypatch.setattr(router_mod, "mode", lambda: "live")
    yield


# ── tests ────────────────────────────────────────────────────────────────────

async def test_dry_run_cancel_marks_intent_cancelled(db):
    """Baseline: dry-run cancel still works as before."""
    router = OrderRouter(db=db)
    orders = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.50, ask_price=0.51, size=10,
        intent_meta=_meta("dry"),
    )
    n = await router.cancel_all_orders()
    assert n == len(orders) == 2
    intents_open = await db.get_open_intents()
    assert intents_open == []
    # Each intent went to 'cancelled' terminal state.
    for o in orders:
        rec = await db.get_order_intent(o.client_order_id)
        assert rec["state"] == "cancelled"


async def test_live_cancel_success_marks_cancelled(db, force_live):
    router = _LiveRouter(db=db, cancel_should_fail=False)
    orders = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.50, ask_price=0.51, size=10,
        intent_meta=_meta("live-ok"),
    )
    n = await router.cancel_all_orders()
    assert n == 2
    assert router.open_count() == 0
    for o in orders:
        rec = await db.get_order_intent(o.client_order_id)
        assert rec["state"] == "cancelled"


async def test_live_cancel_failure_keeps_order_in_open(db, force_live):
    """Cancel ack lost => order STAYS in _open, intent='unknown'."""
    router = _LiveRouter(db=db, cancel_should_fail=True)
    orders = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.50, ask_price=0.51, size=10,
        intent_meta=_meta("live-fail"),
    )
    n = await router.cancel_all_orders()
    assert n == 0                              # broker confirmed nothing
    assert router.open_count() == len(orders)  # nothing dropped
    for o in orders:
        rec = await db.get_order_intent(o.client_order_id)
        assert rec["state"] == "unknown"
        assert "cancel_failed" in (rec.get("error") or "")


async def test_drift_cancel_failure_keeps_order_in_open(db, force_live):
    """Drift detection issues a cancel; failure must NOT drop the order."""
    router = _LiveRouter(db=db, cancel_should_fail=True)
    orders = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.50, ask_price=0.55, size=10,
        intent_meta=_meta("drift-1"),
    )
    assert router.open_count() == 2

    # Re-quote with prices that drift > 0.5%, triggering cancel-and-replace.
    new = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.45, ask_price=0.60, size=10,
        intent_meta=_meta("drift-2"),
    )
    # The two old orders failed to cancel => they remain.
    # The two new orders succeeded => +2.
    assert len(new) == 2
    assert router.open_count() == 4
    for o in orders:
        rec = await db.get_order_intent(o.client_order_id)
        assert rec["state"] == "unknown"


async def test_cancel_pending_resolved_to_cancelled_by_reconciler(db, force_live):
    """Mid-flight: state=cancel_pending → broker says cancelled → final state."""
    router = _LiveRouter(db=db)
    orders = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.50, ask_price=0.51, size=10,
        intent_meta=_meta("cp-1"),
    )
    cid = orders[0].client_order_id
    # Manually park one in cancel_pending — simulates a mid-flight cancel
    # where we want the reconciler to confirm.
    await db.update_order_intent_state(cid, state="cancel_pending")

    # Use a fake broker scripted to return 'cancelled' for that cid.
    class _FakeBroker:
        async def get_order_status(self, *, client_order_id, **_):
            if client_order_id == cid:
                return OrderStatus(state="cancelled")
            return OrderStatus(state="open")
        async def get_positions(self, platform):
            return {}

    pt = PositionTracker()
    rec = Reconciler(
        db=db, broker=_FakeBroker(), position_tracker=pt,
        kill_switch=None, unknown_min_age_seconds=0,
        order_router=router,
    )
    report = await rec.tick()
    assert report.resolved_cancelled == 1
    intent = await db.get_order_intent(cid)
    assert intent["state"] == "cancelled"


async def test_cancel_pending_can_resolve_to_filled(db, force_live):
    """Race: cancel issued, but broker filled it first. Reconciler books fill."""
    router = _LiveRouter(db=db)
    orders = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.50, ask_price=0.51, size=10,
        intent_meta=_meta("cp-2"),
    )
    cid = orders[0].client_order_id  # BID side
    await db.update_order_intent_state(cid, state="cancel_pending")

    class _FakeBroker:
        async def get_order_status(self, *, client_order_id, **_):
            if client_order_id == cid:
                return OrderStatus(
                    state="filled", filled_size=10,
                    avg_fill_price=0.50, fee=0.0,
                )
            return OrderStatus(state="open")
        async def get_positions(self, platform):
            return {}

    pt = PositionTracker()
    rec = Reconciler(
        db=db, broker=_FakeBroker(), position_tracker=pt,
        kill_switch=None, unknown_min_age_seconds=0,
        order_router=router,
    )
    report = await rec.tick()
    assert report.resolved_filled == 1
    assert pt.get_inventory("m1") == 10.0
    intent = await db.get_order_intent(cid)
    assert intent["state"] == "filled"
