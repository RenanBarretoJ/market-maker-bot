"""Configuration loader.

Reads `config.yaml` (strategy parameters) and `.env` (secrets) and exposes
them as two module-level singletons, `CONFIG` and `ENV`, consumed by
every other module. Creates the `data/` folder on import so the SQLite
file can be opened without boilerplate in callers.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _load_env() -> dict[str, str]:
    load_dotenv(PROJECT_ROOT / ".env")
    return {
        "POLYMARKET_PRIVATE_KEY": os.getenv("POLYMARKET_PRIVATE_KEY", ""),
        "POLYMARKET_API_KEY": os.getenv("POLYMARKET_API_KEY", ""),
        "POLYMARKET_PROXY_ADDRESS": os.getenv("POLYMARKET_PROXY_ADDRESS", ""),
        "KALSHI_API_KEY": os.getenv("KALSHI_API_KEY", ""),
        "KALSHI_API_SECRET": os.getenv("KALSHI_API_SECRET", ""),
        "SUPABASE_URL": os.getenv("SUPABASE_URL", ""),
        # Writes need service_role (bypasses RLS). Fall back to SUPABASE_KEY
        # if the service key isn't set, so publishable-only setups still work
        # for read-only/anon-allowed tables.
        "SUPABASE_KEY": (
            os.getenv("SUPABASE_SERVICE_KEY")
            or os.getenv("SUPABASE_KEY", "")
        ),
        "SUPABASE_PUBLISHABLE_KEY": os.getenv("SUPABASE_KEY", ""),
        "SUPABASE_SERVICE_KEY": os.getenv("SUPABASE_SERVICE_KEY", ""),
        "TELEGRAM_BOT_TOKEN": os.getenv("TELEGRAM_BOT_TOKEN", ""),
        "TELEGRAM_CHAT_ID": os.getenv("TELEGRAM_CHAT_ID", ""),
        "NEWSAPI_KEY": os.getenv("NEWSAPI_KEY", ""),
    }


def _ensure_data_dir(cfg: dict[str, Any]) -> None:
    sqlite_path = cfg.get("database", {}).get("sqlite_path", "./data/market_maker.db")
    path = Path(sqlite_path)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    path.parent.mkdir(parents=True, exist_ok=True)


CONFIG_PATH = PROJECT_ROOT / "config.yaml"
CONFIG: dict[str, Any] = _load_yaml(CONFIG_PATH)
ENV: dict[str, str] = _load_env()
_ensure_data_dir(CONFIG)


def reload() -> dict[str, Any]:
    """Re-read config.yaml + .env (used by dashboard /api/config/update)."""
    global CONFIG, ENV
    CONFIG = _load_yaml(CONFIG_PATH)
    ENV = _load_env()
    _ensure_data_dir(CONFIG)
    return CONFIG


def sqlite_path() -> Path:
    path = Path(CONFIG["database"]["sqlite_path"])
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def is_dry_run() -> bool:
    return str(CONFIG.get("bot", {}).get("mode", "dry_run")).lower() == "dry_run"


def mode() -> str:
    return str(CONFIG.get("bot", {}).get("mode", "dry_run")).lower()
