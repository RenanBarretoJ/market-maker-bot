"""Validates that the Supabase project + `_mm` tables are reachable and writable.

Run: `python scripts/validate_supabase.py`

Checks, in order:
    1. .env has SUPABASE_URL + a usable key.
    2. Project responds to /rest/v1/.
    3. Each of the four `_mm` tables answers a SELECT.
    4. The bot's own SupabaseClient can insert + idempotent-upsert + read back.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path so we can import bot/* and database/*
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx

from bot.config import ENV
from database.supabase_client import SupabaseClient


GREEN = "\x1b[32m"
RED = "\x1b[31m"
YELLOW = "\x1b[33m"
RESET = "\x1b[0m"


def ok(msg: str) -> None:
    print(f"{GREEN}[ OK ]{RESET} {msg}")


def fail(msg: str) -> None:
    print(f"{RED}[FAIL]{RESET} {msg}")


def warn(msg: str) -> None:
    print(f"{YELLOW}[WARN]{RESET} {msg}")


async def main() -> int:
    url = ENV.get("SUPABASE_URL") or ""
    key = ENV.get("SUPABASE_KEY") or ""
    pub = ENV.get("SUPABASE_PUBLISHABLE_KEY") or ""
    svc = ENV.get("SUPABASE_SERVICE_KEY") or ""

    print("=" * 60)
    print(" Supabase validation")
    print("=" * 60)

    if not url:
        fail("SUPABASE_URL missing in .env"); return 1
    ok(f"SUPABASE_URL = {url}")

    if not key:
        fail("No usable key: set SUPABASE_SERVICE_KEY (preferred) or SUPABASE_KEY in .env")
        return 1
    which = "service_role" if svc else "publishable/anon"
    ok(f"Using key: {which} (len={len(key)})")
    if pub and not svc:
        warn("Only publishable key set — writes will fail unless RLS allows anon INSERT.")

    headers = {"apikey": key, "Authorization": f"Bearer {key}"}

    # 1) health ping
    async with httpx.AsyncClient(timeout=8) as client:
        try:
            r = await client.get(f"{url.rstrip('/')}/rest/v1/", headers=headers)
        except Exception as exc:
            fail(f"/rest/v1/ unreachable: {exc}"); return 1
    if not (200 <= r.status_code < 500):
        fail(f"/rest/v1/ returned {r.status_code}: {r.text[:200]}"); return 1
    ok(f"/rest/v1/ reachable (status={r.status_code})")

    # 2) SELECT each table
    tables = ["trades_mm", "daily_pnl_mm", "risk_events_mm", "market_stats_mm"]
    all_ok = True
    async with httpx.AsyncClient(timeout=8) as client:
        for t in tables:
            r = await client.get(
                f"{url.rstrip('/')}/rest/v1/{t}?select=*&limit=1",
                headers=headers,
            )
            if r.status_code == 200:
                body = r.json() if r.text else []
                ok(f"{t:20s} -> SELECT ok ({len(body)} rows visible)")
            elif r.status_code == 404:
                fail(f"{t:20s} -> 404 NOT FOUND (run the _mm schema SQL)")
                all_ok = False
            elif r.status_code in (401, 403):
                fail(f"{t:20s} -> {r.status_code} auth error ({r.text[:120]})")
                all_ok = False
            else:
                fail(f"{t:20s} -> {r.status_code}: {r.text[:120]}")
                all_ok = False

    if not all_ok:
        return 2

    # 3) Round-trip via the bot's own client: insert -> read back -> delete.
    print("-" * 60)
    print(" Round-trip (SupabaseClient.upsert_trades)")
    print("-" * 60)
    client = SupabaseClient()
    if not client.is_enabled():
        fail("SupabaseClient.is_enabled() = False — check SUPABASE_URL/KEY wiring")
        return 3

    now = datetime.now(timezone.utc).isoformat()
    probe_local_id = 99_999_999  # sentinel we clean up afterwards
    fake_row = {
        "id": probe_local_id,
        "market_id": "VALIDATION-PROBE",
        "platform": "validation",
        "side": "BID",
        "price": 0.5,
        "size": 1.0,
        "fee": 0.0,
        "pnl": 0.0,
        "executed_at": now,
    }
    wrote = await client.upsert_trades([fake_row])
    if not wrote:
        fail("upsert_trades returned False — service_role needed for writes. "
             "Set SUPABASE_SERVICE_KEY in .env.")
        return 4
    ok("upsert_trades (insert path) ok")

    # Idempotency: re-upsert, should succeed and not duplicate
    wrote_again = await client.upsert_trades([fake_row])
    if not wrote_again:
        fail("second upsert failed"); return 4
    ok("upsert_trades (idempotent on local_id) ok")

    async with httpx.AsyncClient(timeout=8) as c:
        r = await c.get(
            f"{url.rstrip('/')}/rest/v1/trades_mm"
            f"?local_id=eq.{probe_local_id}&select=*",
            headers=headers,
        )
        rows = r.json() if r.status_code == 200 else []
        if len(rows) != 1:
            fail(f"expected 1 probe row, saw {len(rows)}: {json.dumps(rows)[:200]}")
            return 4
        ok(f"probe row readable from Supabase (id={rows[0]['id']})")

        # Clean up
        r = await c.delete(
            f"{url.rstrip('/')}/rest/v1/trades_mm?local_id=eq.{probe_local_id}",
            headers={**headers, "Prefer": "return=minimal"},
        )
        if 200 <= r.status_code < 300:
            ok("probe row deleted — Supabase is clean again")
        else:
            warn(f"could not delete probe row ({r.status_code}); manual cleanup: "
                 f"DELETE FROM trades_mm WHERE local_id = {probe_local_id};")

    print("=" * 60)
    print(f" {GREEN}ALL GREEN — bot está pronto para sincronizar{RESET}")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
