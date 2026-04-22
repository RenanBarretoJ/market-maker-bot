"""Markout report — is our flow toxic?

Reads the `markouts` table in SQLite and prints aggregate post-fill
metrics per (market_id, horizon). The numbers to stare at:

    avg_pnl       : avg $ PnL per fill at this horizon.
                    Positive = we captured real spread.
                    Negative = we were adversely selected.
    hit_rate      : fraction of fills with markout > 0.
                    >55% is healthy; <40% means toxic flow.
    avg_drift     : how the mid moved after our fill, side-adjusted.
                    Positive = mid moved in our favor post-fill.
                    Negative = picked off (stale-quote filled right
                    before price moved).

Usage:
    python scripts/markout_report.py                 # all markets
    python scripts/markout_report.py BTC-15min-up    # single market
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from database.sqlite_db import AsyncSQLiteDB


GREEN = "\x1b[32m"
RED = "\x1b[31m"
YELLOW = "\x1b[33m"
DIM = "\x1b[2m"
RESET = "\x1b[0m"


def _color_pnl(value: float) -> str:
    if value > 0.001:
        return GREEN
    if value < -0.001:
        return RED
    return DIM


def _fmt_pct(value: float) -> str:
    return f"{value * 100:5.1f}%"


async def main(argv: list[str]) -> int:
    market_filter = argv[1] if len(argv) > 1 else None

    db = AsyncSQLiteDB()
    await db.init_db()
    try:
        rows = await db.markout_summary(market_filter)
    finally:
        await db.close()

    if not rows:
        print("No markouts yet. Let the bot run for 5-10 minutes and try again.")
        return 0

    # Header.
    print()
    print(f"{'MARKET':22s} {'H':>4s} {'FILLS':>6s} {'AVG_MARKOUT':>12s} "
          f"{'AVG_PNL':>10s} {'TOT_PNL':>10s} {'HIT_RATE':>9s} {'AVG_DRIFT':>10s}")
    print("-" * 90)

    # Group by market for readability.
    by_market: dict[str, list[dict]] = {}
    for r in rows:
        by_market.setdefault(r["market_id"], []).append(r)

    totals = {"fills": 0, "pnl": 0.0}

    for market_id, market_rows in by_market.items():
        for i, r in enumerate(market_rows):
            label = market_id if i == 0 else ""
            avg_pnl = float(r["avg_pnl"] or 0)
            tot_pnl = float(r["total_pnl"] or 0)
            color = _color_pnl(avg_pnl)
            print(
                f"{label:22s} "
                f"{int(r['horizon_seconds']):>3d}s "
                f"{int(r['n']):>6d} "
                f"{color}{float(r['avg_markout']):>12.5f}{RESET} "
                f"{color}{avg_pnl:>+10.4f}{RESET} "
                f"{color}{tot_pnl:>+10.2f}{RESET} "
                f"{_fmt_pct(float(r['hit_rate'] or 0)):>9s} "
                f"{color}{float(r['avg_drift'] or 0):>+10.5f}{RESET}"
            )
            totals["fills"] += int(r["n"])
            totals["pnl"] += tot_pnl
        print()

    # Bottom-line diagnosis.
    print("-" * 90)
    print(f"{'TOTAL':22s}       {totals['fills']:>6d} "
          f"{' ':>12s} {' ':>10s} "
          f"{_color_pnl(totals['pnl'])}{totals['pnl']:>+10.2f}{RESET}")
    print()

    # Reading guide.
    horizon_300 = [r for r in rows if int(r["horizon_seconds"]) == 300]
    if horizon_300:
        pnl_5min = sum(float(r["total_pnl"] or 0) for r in horizon_300)
        hit_5min = sum(float(r["hit_rate"] or 0) * int(r["n"]) for r in horizon_300)
        n_5min = sum(int(r["n"]) for r in horizon_300)
        avg_hit = hit_5min / n_5min if n_5min > 0 else 0.0

        if pnl_5min > 0 and avg_hit > 0.55:
            verdict = f"{GREEN}HEALTHY{RESET} — markout positivo e hit rate > 55%."
        elif pnl_5min < 0 and avg_hit < 0.45:
            verdict = f"{RED}TOXIC FLOW{RESET} — markout negativo e hit rate < 45%. Live vai perder dinheiro."
        else:
            verdict = f"{YELLOW}BORDERLINE{RESET} — resultados misturados, precisa de mais dados (>500 fills) para decidir."

        print(f"5-min verdict: {verdict}")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv)))
