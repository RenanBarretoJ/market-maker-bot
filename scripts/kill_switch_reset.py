"""Manual kill-switch reset.

Run this **with the bot stopped**. Clears the persisted kill-switch
latch in ``bot_state`` so the next boot comes up unlatched.

Usage::

    python scripts/kill_switch_reset.py [--force] [--reason "manual cleared"]

Without ``--force`` the script prints what it would do and exits.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

# Ensure project root is on sys.path so `bot.*` / `database.*` import.
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent))

from bot.config import sqlite_path                       # noqa: E402
from bot.risk.kill_switch import _STATE_KEY              # noqa: E402
from database.sqlite_db import AsyncSQLiteDB             # noqa: E402


async def _main(args: argparse.Namespace) -> int:
    path = Path(args.db) if args.db else sqlite_path()
    db = AsyncSQLiteDB(path=path)
    await db.init_db()
    try:
        raw = await db.state_get(_STATE_KEY)
        if not raw:
            print("kill switch: no latch in bot_state — already clear.")
            return 0
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            print(f"kill switch: latch unreadable ({raw!r}). Will overwrite.")
            data = {}

        active = bool(data.get("active"))
        reason = data.get("reason", "")
        tripped_at = data.get("tripped_at", 0)
        print(
            f"kill switch latch: active={active} reason={reason!r} "
            f"tripped_at={tripped_at}"
        )
        if not active:
            print("kill switch: latch is not active — nothing to do.")
            return 0
        if not args.force:
            print("Use --force to clear the latch.")
            return 1

        payload = json.dumps({
            "active": False,
            "reset_at": time.time(),
            "reset_reason": args.reason,
            "previous_reason": reason,
        })
        await db.state_set(_STATE_KEY, payload)
        print(
            f"kill switch CLEARED. previous_reason={reason!r} "
            f"reset_reason={args.reason!r}"
        )
        return 0
    finally:
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true",
                        help="actually clear the latch (otherwise dry-run)")
    parser.add_argument("--reason", default="manual_cli_reset",
                        help="audit string recorded with the reset")
    parser.add_argument("--db", default=None,
                        help="override SQLite path (otherwise use config.yaml)")
    args = parser.parse_args()
    sys.exit(asyncio.run(_main(args)))


if __name__ == "__main__":
    main()
