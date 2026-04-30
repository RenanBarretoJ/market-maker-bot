"""Idempotency tests (P0.2)."""
from __future__ import annotations

import pytest

from bot.execution.clordid import make_clordid, make_nonce


def test_clordid_deterministic_same_inputs_same_id():
    a = make_clordid(market_id="m1", side="BID", price=0.42, size=10, nonce="n1")
    b = make_clordid(market_id="m1", side="BID", price=0.42, size=10, nonce="n1")
    assert a == b


def test_clordid_different_nonce_different_id():
    a = make_clordid(market_id="m1", side="BID", price=0.42, size=10, nonce="n1")
    b = make_clordid(market_id="m1", side="BID", price=0.42, size=10, nonce="n2")
    assert a != b


def test_clordid_different_side_different_id():
    a = make_clordid(market_id="m1", side="BID", price=0.42, size=10, nonce="n")
    b = make_clordid(market_id="m1", side="ASK", price=0.42, size=10, nonce="n")
    assert a != b


def test_clordid_different_price_different_id():
    a = make_clordid(market_id="m1", side="BID", price=0.42, size=10, nonce="n")
    b = make_clordid(market_id="m1", side="BID", price=0.43, size=10, nonce="n")
    assert a != b


def test_clordid_format_prefix():
    cid = make_clordid(market_id="m1", side="BID", price=0.42, size=10, nonce="n1")
    assert cid.startswith("mm-")
    assert len(cid) == len("mm-") + 24


def test_clordid_requires_nonce():
    with pytest.raises(ValueError):
        make_clordid(market_id="m1", side="BID", price=0.42, size=10, nonce="")


def test_make_nonce_unique():
    a = make_nonce()
    b = make_nonce()
    assert a != b
