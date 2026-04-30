"""Order intent journal tests (P0.2 / P0.3 partial)."""
from __future__ import annotations

from pathlib import Path

import pytest

from bot.execution.intent import OrderIntentMeta
from bot.execution.order_router import OrderRouter
from database.sqlite_db import AsyncSQLiteDB


@pytest.fixture
async def db(tmp_path: Path):
    d = AsyncSQLiteDB(path=tmp_path / "test.db")
    await d.init_db()
    yield d
    await d.close()


def _meta() -> OrderIntentMeta:
    return OrderIntentMeta(
        nonce="fixed-nonce",
        model_prob=None,
        market_implied_prob=0.50,
        expected_edge_bps=0.0,
        cost_bps=100.0,
    )


async def test_dry_run_intent_goes_pending_then_submitted(db):
    router = OrderRouter(db=db)
    await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.49, ask_price=0.51, size=10,
        intent_meta=_meta(),
    )
    intents = await db.get_open_intents()
    # Two intents (BID + ASK) both in 'submitted' state for dry_run.
    assert len(intents) == 2
    assert all(i["state"] == "submitted" for i in intents)
    assert all(i["mode"] == "dry_run" for i in intents)


async def test_intent_insert_is_idempotent(db):
    """Re-submitting with the same nonce must NOT duplicate the journal row."""
    router = OrderRouter(db=db)
    await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.49, ask_price=0.51, size=10,
        intent_meta=_meta(),
    )
    # Same nonce + same prices => same clordids => second call is idempotent.
    await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.49, ask_price=0.51, size=10,
        intent_meta=_meta(),
    )
    intents = await db.get_open_intents()
    assert len(intents) == 2  # not 4


async def test_different_nonce_creates_distinct_intents(db):
    router = OrderRouter(db=db)
    meta_a = OrderIntentMeta(
        nonce="A", model_prob=None, market_implied_prob=0.5,
        expected_edge_bps=0, cost_bps=100,
    )
    meta_b = OrderIntentMeta(
        nonce="B", model_prob=None, market_implied_prob=0.5,
        expected_edge_bps=0, cost_bps=100,
    )
    await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.49, ask_price=0.51, size=10, intent_meta=meta_a,
    )
    await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.49, ask_price=0.51, size=10, intent_meta=meta_b,
    )
    intents = await db.get_open_intents()
    assert len(intents) == 4


async def test_clordid_present_in_open_orders(db):
    router = OrderRouter(db=db)
    orders = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.49, ask_price=0.51, size=10, intent_meta=_meta(),
    )
    assert all(o.client_order_id.startswith("mm-") for o in orders)
