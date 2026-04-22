"""Supabase REST client (offline-first).

Thin wrapper over the Supabase HTTP API. If `SUPABASE_URL` or
`SUPABASE_KEY` are missing, every method returns `True` and logs
debug-level so the bot runs fine fully offline. Network / HTTP errors
never propagate — the `SyncManager` can retry next tick.
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from bot.config import ENV
from bot.utils.logger import get_logger


log = get_logger(__name__)


class SupabaseClient:
    """Minimal async REST client tuned for bulk upserts."""

    def __init__(self) -> None:
        self._url = (ENV.get("SUPABASE_URL") or "").rstrip("/")
        self._key = ENV.get("SUPABASE_KEY") or ""
        self._enabled = bool(self._url and self._key)
        self._headers = {
            "apikey": self._key,
            "Authorization": f"Bearer {self._key}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates,return=minimal",
        }

    def is_enabled(self) -> bool:
        return self._enabled

    async def health_check(self) -> bool:
        if not self._enabled:
            return True
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(
                    f"{self._url}/rest/v1/",
                    headers={"apikey": self._key, "Authorization": f"Bearer {self._key}"},
                )
                return 200 <= r.status_code < 300
        except Exception as exc:
            log.warning("supabase health check failed: %s", exc)
            return False

    # All tables are `_mm`-suffixed so the bot can share one Supabase
    # project with the Kalshi directional-trading codebase without collisions.
    async def upsert_trades(self, trades: list[dict[str, Any]]) -> bool:
        return await self._upsert("trades_mm", [self._shape_trade(t) for t in trades],
                                  on_conflict="local_id")

    async def upsert_daily_pnl(self, records: list[dict[str, Any]]) -> bool:
        return await self._upsert("daily_pnl_mm", [self._shape_daily(r) for r in records],
                                  on_conflict="date")

    async def upsert_risk_events(self, events: list[dict[str, Any]]) -> bool:
        return await self._upsert("risk_events_mm", [self._shape_event(e) for e in events],
                                  on_conflict="local_id")

    async def _upsert(
        self, table: str, rows: list[dict[str, Any]], *, on_conflict: str,
    ) -> bool:
        if not rows:
            return True
        if not self._enabled:
            log.debug("supabase offline: would upsert %d rows into %s",
                      len(rows), table)
            return True
        url = f"{self._url}/rest/v1/{table}?on_conflict={on_conflict}"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                r = await client.post(url, headers=self._headers,
                                      content=json.dumps(rows))
            if 200 <= r.status_code < 300:
                return True
            log.warning("supabase upsert %s non-2xx: %s %s",
                        table, r.status_code, r.text[:200])
            return False
        except Exception as exc:
            log.warning("supabase upsert %s failed: %s", table, exc)
            return False

    @staticmethod
    def _shape_trade(t: dict[str, Any]) -> dict[str, Any]:
        return {
            "local_id": int(t["id"]),
            "market_id": t["market_id"],
            "platform": t["platform"],
            "side": t["side"],
            "price": float(t["price"]),
            "size": float(t["size"]),
            "fee": float(t.get("fee") or 0),
            "pnl": float(t["pnl"]) if t.get("pnl") is not None else None,
            "executed_at": t["executed_at"],
        }

    @staticmethod
    def _shape_daily(r: dict[str, Any]) -> dict[str, Any]:
        return {
            "date": r["date"],
            "realized_pnl": float(r.get("realized_pnl") or 0),
            "num_trades": int(r.get("num_trades") or 0),
            "fill_rate": float(r.get("fill_rate") or 0),
            "capital_end": float(r["capital_end"]) if r.get("capital_end") is not None else None,
        }

    @staticmethod
    def _shape_event(e: dict[str, Any]) -> dict[str, Any]:
        details_raw = e.get("details")
        details: Any = None
        if isinstance(details_raw, str):
            try:
                details = json.loads(details_raw)
            except json.JSONDecodeError:
                details = {"raw": details_raw}
        elif isinstance(details_raw, dict):
            details = details_raw
        return {
            "local_id": int(e["id"]),
            "event_type": e["event_type"],
            "reason": e.get("reason"),
            "details": details,
            "occurred_at": e["occurred_at"],
        }
