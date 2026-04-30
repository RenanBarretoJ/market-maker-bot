"""OrderRouter rounds prices to the market's tick before journaling."""
from __future__ import annotations

from pathlib import Path

import pytest

from bot.data.market_registry import MarketRegistry
from bot.execution.intent import OrderIntentMeta
from bot.execution.order_router import OrderRouter
from database.sqlite_db import AsyncSQLiteDB


@pytest.fixture
async def db(tmp_path: Path):
    d = AsyncSQLiteDB(path=tmp_path / "tick.db")
    await d.init_db()
    yield d
    await d.close()


def _registry(market_id: str = "m1", tick_size: float | None = None) -> MarketRegistry:
    cfg = {"platforms": {"polymarket": {"enabled": True, "markets": [
        {"id": market_id, "tick_size": tick_size},
    ]}}}
    return MarketRegistry(cfg)


def _meta() -> OrderIntentMeta:
    return OrderIntentMeta(
        nonce="t-nonce", model_prob=None,
        market_implied_prob=0.5, expected_edge_bps=0, cost_bps=100,
    )


async def test_off_tick_price_is_rounded_in_journal(db):
    router = OrderRouter(db=db, registry=_registry())   # default 0.01 tick
    orders = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.5347, ask_price=0.5573, size=10,
        intent_meta=_meta(),
    )
    assert {o.price for o in orders} == {0.53, 0.56}
    intents = await db.get_open_intents()
    journaled_prices = sorted(i["price"] for i in intents)
    # banker's: 0.5347 -> 0.53, 0.5573 -> 0.56 (4-cent rounding away)
    assert journaled_prices == pytest.approx([0.53, 0.56])


async def test_per_market_override_finer_tick(db):
    router = OrderRouter(db=db, registry=_registry(tick_size=0.001))
    orders = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.5347, ask_price=0.5573, size=10,
        intent_meta=_meta(),
    )
    prices = sorted(o.price for o in orders)
    assert prices == pytest.approx([0.535, 0.557])


async def test_already_on_tick_passes_through(db):
    router = OrderRouter(db=db, registry=_registry())
    orders = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.50, ask_price=0.55, size=10,
        intent_meta=_meta(),
    )
    assert {o.price for o in orders} == {0.50, 0.55}


async def test_clordid_uses_rounded_price_for_idempotency(db):
    """Submitting the off-tick price again with the same nonce must hit
    the SAME journaled clordid (because the rounded price is the input)."""
    router = OrderRouter(db=db, registry=_registry())
    a = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.5347, ask_price=0.5573, size=10,
        intent_meta=_meta(),
    )
    b = await router.place_two_sided(
        market_id="m1", platform="polymarket",
        bid_price=0.5341, ask_price=0.5570, size=10,    # rounds to same ticks
        intent_meta=_meta(),                             # same nonce
    )
    # Second call collides with same clordids => INSERT OR IGNORE no-ops,
    # router returns no new OpenOrders.
    assert b == []
    intents = await db.get_open_intents()
    assert len(intents) == 2
