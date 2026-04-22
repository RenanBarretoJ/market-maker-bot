"""FastAPI dashboard backend.

Serves the static `index.html` + REST endpoints + WebSocket. Can be run
standalone (`uvicorn main:app`) for historical inspection of the local
SQLite DB, or mounted by `bot/main.py` so live events are broadcast in
real time.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from bot.config import CONFIG
from bot.utils.logger import get_logger
from dashboard.backend.state_bridge import StateBridge
from dashboard.backend.ws import WSBroadcaster
from database.sqlite_db import AsyncSQLiteDB


log = get_logger(__name__)

DASHBOARD_DIR = Path(__file__).resolve().parent.parent
INDEX_PATH = DASHBOARD_DIR / "index.html"


class ControlRequest(BaseModel):
    action: str  # pause | resume | kill | reset


class ConfigUpdateRequest(BaseModel):
    gamma: float | None = None
    kappa: float | None = None
    min_edge: float | None = None


class BacktestRequest(BaseModel):
    market_id: str
    start_date: str | None = None
    end_date: str | None = None
    gamma: float | None = None
    kappa: float | None = None
    min_edge: float | None = None
    optimize: bool = False


state_bridge = StateBridge()
broadcaster = WSBroadcaster()

app = FastAPI(title="Market Maker Dashboard")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def _on_startup() -> None:
    """When run standalone, open a local DB read-view for the bridge."""
    if state_bridge._bot is None:
        fake_bot = type("ReadOnlyBot", (), {})()
        fake_bot.db = AsyncSQLiteDB()
        await fake_bot.db.init_db()
        fake_bot.registry = None
        fake_bot.quote_manager = None
        fake_bot.position_tracker = None
        fake_bot.event_guard = None
        fake_bot.kill_switch = None
        fake_bot.order_router = None
        state_bridge.bind(fake_bot)
        log.info("dashboard backend started in read-only mode")


@app.get("/")
async def root() -> FileResponse:
    return FileResponse(INDEX_PATH)


@app.get("/index.html")
async def index_html() -> FileResponse:
    return FileResponse(INDEX_PATH)


@app.get("/api/metrics")
async def api_metrics() -> JSONResponse:
    return JSONResponse(await state_bridge.get_current_metrics())


@app.get("/api/markets")
async def api_markets() -> JSONResponse:
    return JSONResponse({"markets": await state_bridge.get_active_markets()})


@app.get("/api/trades")
async def api_trades(limit: int = 50) -> JSONResponse:
    return JSONResponse({"trades": await state_bridge.get_recent_trades(limit=limit)})


@app.get("/api/performance/daily")
async def api_performance_daily(days: int = 30) -> JSONResponse:
    return JSONResponse({"history": await state_bridge.get_daily_history(days=days)})


@app.post("/api/control")
async def api_control(req: ControlRequest) -> JSONResponse:
    ok = await state_bridge.execute_control(req.action)
    await broadcaster.broadcast("status_change", {"action": req.action, "ok": ok})
    return JSONResponse({"ok": ok, "action": req.action})


@app.post("/api/config/update")
async def api_config_update(req: ConfigUpdateRequest) -> JSONResponse:
    """Live-update pricing params. Changes config.yaml and reloads CONFIG."""
    import yaml
    from bot.config import PROJECT_ROOT, reload as cfg_reload
    path = PROJECT_ROOT / "config.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    pricing = data.setdefault("pricing", {})
    if req.gamma is not None:
        pricing["gamma"] = float(req.gamma)
    if req.kappa is not None:
        pricing["kappa"] = float(req.kappa)
    if req.min_edge is not None:
        pricing["min_edge"] = float(req.min_edge)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    cfg_reload()

    bot = state_bridge._bot
    pricer = getattr(bot, "pricer", None)
    if pricer is not None:
        if req.gamma is not None:
            pricer.gamma = float(req.gamma)
        if req.kappa is not None:
            pricer.kappa = float(req.kappa)

    return JSONResponse({"ok": True, "pricing": pricing})


@app.post("/api/backtest/run")
async def api_backtest_run(req: BacktestRequest) -> JSONResponse:
    """Run a backtest (or grid-search) and return the result."""
    try:
        from backtesting.backtest_engine import BacktestEngine
        from backtesting.param_optimizer import ParamOptimizer
    except ImportError:
        return JSONResponse({"ok": False, "error": "backtesting module not ready"},
                            status_code=503)

    db = state_bridge.db
    if db is None:
        return JSONResponse({"ok": False, "error": "no db"}, status_code=503)

    if req.optimize:
        opt = ParamOptimizer(db)
        result = await opt.grid_search(
            req.market_id, start_date=req.start_date, end_date=req.end_date,
        )
        return JSONResponse({"ok": True, "optimize": True, "result": result})

    eng = BacktestEngine(db)
    result = await eng.run(
        market_id=req.market_id,
        start_date=req.start_date,
        end_date=req.end_date,
        gamma=req.gamma or float(CONFIG["pricing"]["gamma"]),
        kappa=req.kappa or float(CONFIG["pricing"]["kappa"]),
        min_edge=req.min_edge or float(CONFIG["pricing"]["min_edge"]),
    )
    return JSONResponse({"ok": True, "optimize": False, "result": result.to_dict()})


@app.get("/api/backtest/results")
async def api_backtest_results(market_id: str | None = None, limit: int = 20) -> JSONResponse:
    db = state_bridge.db
    if db is None:
        return JSONResponse({"results": []})
    results = await db.get_top_backtest_results(market_id=market_id, limit=limit)
    return JSONResponse({"results": results})


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await broadcaster.connect(ws)
    try:
        while True:
            # Keep the socket alive; we don't need client messages.
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:  # pragma: no cover - defensive
        pass
    finally:
        await broadcaster.disconnect(ws)


def attach_bot(bot: Any) -> None:
    """Wire a running Bot into the dashboard (called from main.py)."""
    state_bridge.bind(bot)


def get_broadcaster() -> WSBroadcaster:
    return broadcaster
