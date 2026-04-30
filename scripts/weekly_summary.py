"""Weekly health snapshot.

Run this at the end of the dry_run window. Gives a single-screen view of:

  * trades booked + simulated PnL
  * markout per market and per horizon (the alpha signal)
  * open intents by state (any 'unknown'/'cancel_pending' is bad)
  * kill-switch state (latched? why?)
  * position vs. last book mid

Usage::

    python scripts/weekly_summary.py
    python scripts/weekly_summary.py --days 7
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path

# Windows cp1252 console can't encode the box-drawing characters used below.
with suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8")
with suppress(Exception):
    sys.stderr.reconfigure(encoding="utf-8")

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent))

from bot.config import sqlite_path                              # noqa: E402
from bot.risk.kill_switch import _STATE_KEY                     # noqa: E402
from database.sqlite_db import AsyncSQLiteDB                    # noqa: E402


def _line() -> None:
    print("─" * 78)


async def _summary(args: argparse.Namespace) -> int:
    db = AsyncSQLiteDB(path=sqlite_path())
    await db.init_db()
    try:
        cutoff = (datetime.utcnow() - timedelta(days=args.days)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        # ── trades + simulated PnL ─────────────────────────────────────────
        conn = db._require()
        cur = await conn.execute(
            """
            SELECT market_id, side, COUNT(*) AS n,
                   SUM(price * size) AS notional,
                   SUM(COALESCE(pnl, 0)) AS pnl,
                   SUM(COALESCE(fee, 0)) AS fees
              FROM trades
             WHERE executed_at >= ?
             GROUP BY market_id, side
             ORDER BY market_id, side
            """,
            (cutoff,),
        )
        trade_rows = [dict(r) for r in await cur.fetchall()]

        cur = await conn.execute(
            "SELECT COUNT(*) AS n, SUM(COALESCE(pnl, 0)) AS pnl FROM trades "
            "WHERE executed_at >= ?",
            (cutoff,),
        )
        agg = dict((await cur.fetchone()) or {"n": 0, "pnl": 0.0})

        # ── open intents by state ──────────────────────────────────────────
        cur = await conn.execute(
            "SELECT state, COUNT(*) AS n FROM order_intents GROUP BY state"
        )
        state_rows = [dict(r) for r in await cur.fetchall()]
        state_counts: dict[str, int] = defaultdict(int)
        for r in state_rows:
            state_counts[r["state"]] = int(r["n"])

        # ── kill switch latch ──────────────────────────────────────────────
        ks_raw = await db.state_get(_STATE_KEY)
        ks_active = False
        ks_reason = ""
        if ks_raw:
            try:
                ksd = json.loads(ks_raw)
                ks_active = bool(ksd.get("active"))
                ks_reason = str(ksd.get("reason", ""))
            except (ValueError, TypeError):
                ks_reason = "<unparseable>"

        # ── markouts ───────────────────────────────────────────────────────
        markout_rows = await db.markout_summary()

        # ── execution mode + last restart ──────────────────────────────────
        mode = await db.state_get("execution_mode") or "?"
        last_restart = await db.state_get("last_restart") or "?"

        # ── market_state (current view of book + inventory) ────────────────
        cur = await conn.execute("SELECT * FROM market_state")
        states = [dict(r) for r in await cur.fetchall()]

        # ────────────── render ──────────────────────────────────────────────
        _line()
        print(f" WEEKLY SUMMARY — last {args.days}d   |   mode={mode}")
        print(f" last_restart={last_restart}")
        _line()

        print(" TRADES")
        if not trade_rows:
            print("   (no trades booked in window)")
        else:
            print(f"   {'market':<26} {'side':<5} {'n':>5} {'notional':>12} "
                  f"{'pnl':>10} {'fees':>8}")
            for r in trade_rows:
                print(f"   {str(r['market_id'])[:26]:<26} "
                      f"{r['side']:<5} {int(r['n']):>5} "
                      f"{float(r['notional'] or 0):>12.2f} "
                      f"{float(r['pnl'] or 0):>10.2f} "
                      f"{float(r['fees'] or 0):>8.2f}")
            print(f"   {'TOTAL':<32} {int(agg.get('n') or 0):>5} "
                  f"{'':>12} {float(agg.get('pnl') or 0):>10.2f}")
        _line()

        print(" ORDER INTENTS BY STATE")
        for state in (
            "submitted", "filled", "partial", "cancelled",
            "rejected", "pending", "unknown", "cancel_pending",
        ):
            n = state_counts.get(state, 0)
            tag = "  ⚠️ " if state in ("unknown", "cancel_pending") and n else "    "
            print(f"   {tag}{state:<18} {n:>6}")
        _line()

        print(" MARKOUTS  (avg per fill, in price units; >0 = our side won)")
        if not markout_rows:
            print("   (no markouts computed yet — needs fills + horizon to elapse)")
        else:
            print(f"   {'market':<26} {'h(s)':>5} {'n':>4} "
                  f"{'avg_pnl':>10} {'avg_mk':>10} {'hit_rate':>9}")
            for r in markout_rows:
                hit = float(r.get("hit_rate") or 0) * 100
                print(f"   {str(r['market_id'])[:26]:<26} "
                      f"{int(r['horizon_seconds']):>5} {int(r['n']):>4} "
                      f"{float(r.get('avg_pnl') or 0):>10.4f} "
                      f"{float(r.get('avg_markout') or 0):>10.4f} "
                      f"{hit:>8.1f}%")
        _line()

        print(" KILL SWITCH")
        print(f"   active={ks_active}  reason={ks_reason!r}")
        _line()

        print(" CURRENT POSITIONS")
        if not states:
            print("   (no market_state rows)")
        else:
            print(f"   {'market':<26} {'inv':>10} {'mid':>8} "
                  f"{'unrealized':>12}")
            for s in states:
                print(f"   {str(s['market_id'])[:26]:<26} "
                      f"{float(s.get('inventory') or 0):>10.4f} "
                      f"{float(s.get('mid') or 0):>8.4f} "
                      f"{float(s.get('unrealized_pnl') or 0):>12.4f}")
        _line()

        # ── verdict heuristic (what the operator should look at) ──────────
        problems: list[str] = []
        if state_counts.get("unknown", 0) > 0:
            problems.append(
                f"{state_counts['unknown']} 'unknown' intents — reconciler not draining"
            )
        if state_counts.get("cancel_pending", 0) > 0:
            problems.append(
                f"{state_counts['cancel_pending']} 'cancel_pending' intents — broker not acking"
            )
        if ks_active:
            problems.append(f"kill switch LATCHED ({ks_reason})")

        # markout verdict
        bad_markouts: list[str] = []
        for r in markout_rows:
            if int(r["horizon_seconds"]) >= 60 and float(r.get("avg_markout") or 0) < 0:
                bad_markouts.append(str(r["market_id"]))
        if bad_markouts:
            problems.append(
                "negative 60s markout on: " + ", ".join(sorted(set(bad_markouts)))
            )

        print(" VERDICT")
        if not problems and not markout_rows:
            print("   No blocking issues, but no markouts yet — keep running.")
        elif not problems:
            print("   ✅ Clean. Markouts present and non-negative.")
        else:
            print("   ⚠️  Issues to investigate:")
            for p in problems:
                print(f"     • {p}")
        _line()
        return 0
    finally:
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=7,
                        help="window in days (default 7)")
    args = parser.parse_args()
    sys.exit(asyncio.run(_summary(args)))


if __name__ == "__main__":
    main()
