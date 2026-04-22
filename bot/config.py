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
    # Polymarket CLOB requires 3-leg auth (key/secret/passphrase) for L2
    # signed requests plus a Polygon wallet private key for L1 on-chain order
    # signing. POLYGON_PRIVATE_KEY is the canonical name we use; the legacy
    # POLYMARKET_PRIVATE_KEY is kept as a fallback so existing configs work.
    polygon_pk = (
        os.getenv("POLYGON_PRIVATE_KEY")
        or os.getenv("POLYMARKET_PRIVATE_KEY", "")
    )
    return {
        # Polymarket
        "POLYGON_PRIVATE_KEY": polygon_pk,
        "POLYMARKET_PRIVATE_KEY": polygon_pk,  # alias, same value
        "POLYMARKET_API_KEY": os.getenv("POLYMARKET_API_KEY", ""),
        "POLYMARKET_API_SECRET": os.getenv("POLYMARKET_API_SECRET", ""),
        "POLYMARKET_API_PASSPHRASE": os.getenv("POLYMARKET_API_PASSPHRASE", ""),
        "POLYMARKET_PROXY_ADDRESS": os.getenv("POLYMARKET_PROXY_ADDRESS", ""),
        # Kalshi (v3 signed requests: API key id + RSA private key file)
        "KALSHI_API_KEY_ID": os.getenv("KALSHI_API_KEY_ID", ""),
        "KALSHI_PRIVATE_KEY_PATH": os.getenv("KALSHI_PRIVATE_KEY_PATH", ""),
        # Legacy Kalshi v2 creds, kept for back-compat with older setups:
        "KALSHI_API_KEY": os.getenv("KALSHI_API_KEY", ""),
        "KALSHI_API_SECRET": os.getenv("KALSHI_API_SECRET", ""),
        # Supabase — writes need service_role (bypasses RLS). Fall back to the
        # publishable key if only that is set (reads work, writes depend on RLS).
        "SUPABASE_URL": os.getenv("SUPABASE_URL", ""),
        "SUPABASE_KEY": (
            os.getenv("SUPABASE_SERVICE_KEY")
            or os.getenv("SUPABASE_KEY", "")
        ),
        "SUPABASE_PUBLISHABLE_KEY": os.getenv("SUPABASE_KEY", ""),
        "SUPABASE_SERVICE_KEY": os.getenv("SUPABASE_SERVICE_KEY", ""),
        # Telegram + news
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
