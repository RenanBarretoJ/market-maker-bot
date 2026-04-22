"""Bridge between the running Bot and the FastAPI dashboard.

FastAPI routes never touch `Bot` internals directly; they call into
`StateBridge`, which formats SQLite reads into JSON-friendly dicts and
routes control-plane actions (pause/resume/kill) through a thread-safe
interface. The bot can also be `None` when the dashboard runs standalone
(e.g. for historical inspection); every method degrades gracefully.
"""
from __future__ import annotations

from typing import Any


class StateBridge:
    """Read-only view + narrow control interface over a running Bot."""

    def __init__(self, bot: Any = None) -> None:
        self._bot = bot

    def bind(self, bot: Any) -> None:
        self._bot = bot

    @property
    def db(self) -> Any:
        return getattr(self._bot, "db", None)

    # ---------- read ----------

    async def get_current_metrics(self) -> dict[str, Any]:
        db = self.db
        pnl_today = 0.0
        num_trades = 0
        if db is not None:
            row = await db.get_daily_pnl()
            pnl_today = float(row.get("realized_pnl") or 0.0)
            num_trades = int(row.get("num_trades") or 0)

        fill_rates = {}
        total_exposure = 0.0
        if self._bot is not None:
            qm = getattr(self._bot, "quote_manager", None)
            if qm is not None:
                fill_rates = qm.all_fill_rates()
            pt = getattr(self._bot, "position_tracker", None)
            if pt is not None:
                total_exposure = pt.get_total_exposure()

        status = self._status()
        markets_active = 0
        if self._bot is not None and getattr(self._bot, "registry", None):
            markets_active = len(self._bot.registry.get_all_markets())

        equity_curve = []
        if db is not None:
            equity_curve = await db.get_equity_curve(hours=24)

        return {
            "pnl_today": pnl_today,
            "pnl_total": pnl_today,  # rolled up separately in sync, kept simple here
            "num_trades": num_trades,
            "fill_rate": (sum(fill_rates.values()) / len(fill_rates)) if fill_rates else 0.0,
            "markets_active": markets_active,
            "total_exposure": total_exposure,
            "status": status,
            "mode": self._mode(),
            "equity_curve": equity_curve,
        }

    async def get_active_markets(self) -> list[dict[str, Any]]:
        db = self.db
        if db is None:
            return []
        rows = await db.get_all_market_states()
        registry = getattr(self._bot, "registry", None) if self._bot else None
        guard = getattr(self._bot, "event_guard", None) if self._bot else None
        out: list[dict[str, Any]] = []
        for r in rows:
            market_meta = registry.get_market(r["market_id"]) if registry else None
            paused = guard.is_paused(r["market_id"]) if guard else False
            out.append({
                "market_id": r["market_id"],
                "platform": r["platform"],
                "category": (market_meta or {}).get("category", ""),
                "bid": r.get("bid"),
                "ask": r.get("ask"),
                "mid": r.get("mid"),
                "spread": (
                    (r["ask"] - r["bid"]) if r.get("bid") and r.get("ask") else None
                ),
                "inventory": r.get("inventory"),
                "unrealized_pnl": r.get("unrealized_pnl"),
                "status": "paused" if paused else "active",
                "last_update": r.get("last_update"),
            })
        return out

    async def get_recent_trades(self, limit: int = 50) -> list[dict[str, Any]]:
        db = self.db
        if db is None:
            return []
        return await db.get_recent_trades(limit)

    async def get_daily_history(self, days: int = 30) -> list[dict[str, Any]]:
        db = self.db
        if db is None:
            return []
        return await db.get_daily_pnl_history(days)

    # ---------- control ----------

    async def execute_control(self, action: str) -> bool:
        action = (action or "").lower()
        if self._bot is None:
            return False
        guard = getattr(self._bot, "event_guard", None)
        kill = getattr(self._bot, "kill_switch", None)
        router = getattr(self._bot, "order_router", None)

        if action == "pause":
            if guard is not None:
                guard.pause_all(seconds=60 * 60, reason="dashboard")
            return True
        if action == "resume":
            if guard is not None:
                guard.resume_all()
            return True
        if action == "kill":
            if router is not None:
                await router.cancel_all_orders()
            if kill is not None:
                await kill.trigger(reason="dashboard", details={"source": "dashboard"})
            return True
        if action == "reset":
            if kill is not None:
                kill.reset()
            return True
        return False

    # ---------- helpers ----------

    def _status(self) -> str:
        if self._bot is None:
            return "offline"
        ks = getattr(self._bot, "kill_switch", None)
        if ks is not None and ks.is_active:
            return "kill"
        guard = getattr(self._bot, "event_guard", None)
        if guard is not None and guard._global_pause_until > 0:
            import time
            if guard._global_pause_until > time.time():
                return "paused"
        return "active"

    def _mode(self) -> str:
        if self._bot is None:
            return "unknown"
        from bot.config import mode
        return mode()
