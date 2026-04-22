"""WebSocket broadcaster for the dashboard.

Holds a list of live client connections and fans events (fills, alerts,
status changes, metrics updates) out to all of them. Dead connections
are detected on write and evicted without raising.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import WebSocket

from bot.utils.logger import get_logger


log = get_logger(__name__)


class WSBroadcaster:
    """Thread-safe fan-out of JSON events to N dashboard clients."""

    def __init__(self) -> None:
        self._clients: list[WebSocket] = []
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.append(ws)
        log.info("dashboard ws connected (%d total)", len(self._clients))

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            if ws in self._clients:
                self._clients.remove(ws)

    async def broadcast(self, event_type: str, data: dict[str, Any]) -> None:
        payload = json.dumps({"type": event_type, "data": data})
        async with self._lock:
            clients = list(self._clients)
        dead: list[WebSocket] = []
        for c in clients:
            try:
                await c.send_text(payload)
            except Exception:
                dead.append(c)
        if dead:
            async with self._lock:
                for d in dead:
                    if d in self._clients:
                        self._clients.remove(d)
