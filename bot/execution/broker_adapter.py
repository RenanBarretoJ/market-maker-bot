"""Broker adapter contract.

The reconciler does not care which exchange is on the other end. It
talks to a ``BrokerAdapter`` whose only job is to answer two questions:

  * "What's the status of the order I sent you with this clordid?"
  * "What positions do you think I hold?"

A real Polymarket / Kalshi adapter is plugged in when the live execution
path is wired (Phase 4). Until then, we ship a ``NullBrokerAdapter``
that knows nothing — the reconciler runs against it as a no-op, which
is the right behavior for dry_run.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass
class OrderStatus:
    """Broker-side view of one order."""

    state: str                              # 'filled'|'partial'|'rejected'|'cancelled'|'open'|'unknown'
    filled_size: float = 0.0
    avg_fill_price: float = 0.0
    fee: float = 0.0
    broker_order_id: str | None = None
    error: str | None = None


@runtime_checkable
class BrokerAdapter(Protocol):
    """Read-only broker view used for reconciliation."""

    async def get_order_status(
        self,
        *,
        client_order_id: str,
        broker_order_id: str | None,
        platform: str,
    ) -> OrderStatus:
        ...

    async def get_positions(self, platform: str) -> dict[str, float]:
        """Return broker's view of signed inventory: ``market_id -> size``."""
        ...


class NullBrokerAdapter:
    """No-op adapter. Returns 'unknown' for every order, no positions.

    Safe default — when this is plugged in, the reconciler will leave
    'unknown' intents alone and report zero divergence. This matches
    dry-run reality: there's no broker to ask.
    """

    async def get_order_status(
        self,
        *,
        client_order_id: str,
        broker_order_id: str | None,
        platform: str,
    ) -> OrderStatus:
        return OrderStatus(state="unknown", broker_order_id=broker_order_id)

    async def get_positions(self, platform: str) -> dict[str, float]:
        return {}
