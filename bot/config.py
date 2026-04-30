"""Configuration loader.

Reads `config.yaml` (strategy parameters) and `.env` (secrets) and exposes
them as two module-level singletons, `CONFIG` and `ENV`, consumed by
every other module. Creates the `data/` folder on import so the SQLite
file can be opened without boilerplate in callers.

LIVE MODE has a triple-lock (yaml + env + flag-file + ack-string). Any
missing lacre keeps the bot in dry_run. Default is fail-safe to dry_run.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parent.parent

# ── live-mode locks ─────────────────────────────────────────────────────────
LIVE_ENABLED_FLAG = PROJECT_ROOT / "data" / "LIVE_ENABLED"
EXECUTION_MODE_ENV = "BOT_EXECUTION_MODE"          # "dry_run" | "live"
LIVE_ACK_ENV = "BOT_LIVE_ACK"
REQUIRED_LIVE_ACK = "I_UNDERSTAND_REAL_MONEY_WILL_BE_AT_RISK"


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
        # Supabase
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


def _check_env_file_perms() -> None:
    """On POSIX, refuse to boot if `.env` is group/world-readable."""
    if os.name != "posix":
        return
    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists():
        return
    mode_bits = stat.S_IMODE(env_path.stat().st_mode)
    if mode_bits & 0o077:
        raise RuntimeError(
            f".env tem permissões {oct(mode_bits)} (outros podem ler). "
            f"Corrija com: chmod 600 {env_path}"
        )


def _validate_config(cfg: dict[str, Any]) -> None:
    """Fail-fast on invariants we MUST hold before going live or sim."""
    bot_cfg = cfg.get("bot", {}) or {}
    risk_cfg = cfg.get("risk", {}) or {}
    pricing_cfg = cfg.get("pricing", {}) or {}

    mode_value = str(bot_cfg.get("mode", "")).lower()
    if mode_value not in ("dry_run", "live"):
        raise ValueError(
            f"bot.mode inválido: {bot_cfg.get('mode')!r} "
            f"(esperado 'dry_run' ou 'live')"
        )
    try:
        max_dl = float(risk_cfg.get("max_daily_loss", 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("risk.max_daily_loss deve ser numérico") from exc
    if max_dl >= 0:
        raise ValueError(
            f"risk.max_daily_loss deve ser negativo (recebido {max_dl})"
        )
    try:
        max_exp = float(risk_cfg.get("max_total_exposure", 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("risk.max_total_exposure deve ser numérico") from exc
    if max_exp <= 0:
        raise ValueError("risk.max_total_exposure deve ser > 0")
    try:
        gamma = float(pricing_cfg.get("gamma", 0))
        kappa = float(pricing_cfg.get("kappa", 0))
        min_edge = float(pricing_cfg.get("min_edge", 0))
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "pricing.{gamma,kappa,min_edge} devem ser numéricos"
        ) from exc
    if gamma <= 0:
        raise ValueError("pricing.gamma deve ser > 0")
    if kappa <= 0:
        raise ValueError("pricing.kappa deve ser > 0")
    if not (0 < min_edge < 0.5):
        raise ValueError("pricing.min_edge deve estar em (0, 0.5)")


CONFIG_PATH = PROJECT_ROOT / "config.yaml"
CONFIG: dict[str, Any] = _load_yaml(CONFIG_PATH)
ENV: dict[str, str] = _load_env()
_ensure_data_dir(CONFIG)
_check_env_file_perms()
_validate_config(CONFIG)


def reload() -> dict[str, Any]:
    """Re-read config.yaml + .env (used by dashboard /api/config/update)."""
    global CONFIG, ENV
    new_cfg = _load_yaml(CONFIG_PATH)
    _validate_config(new_cfg)
    CONFIG = new_cfg
    ENV = _load_env()
    _ensure_data_dir(CONFIG)
    return CONFIG


def sqlite_path() -> Path:
    path = Path(CONFIG["database"]["sqlite_path"])
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def is_live_mode() -> bool:
    """LIVE only if ALL FOUR locks are armed.

    Locks:
      1. yaml: ``bot.mode == 'live'``
      2. env:  ``BOT_EXECUTION_MODE == 'live'``
      3. flag: file ``data/LIVE_ENABLED`` exists
      4. ack:  ``BOT_LIVE_ACK`` matches ``REQUIRED_LIVE_ACK``
    """
    yaml_says_live = (
        str(CONFIG.get("bot", {}).get("mode", "dry_run")).lower() == "live"
    )
    env_says_live = (
        os.getenv(EXECUTION_MODE_ENV, "dry_run").lower() == "live"
    )
    flag_file_exists = LIVE_ENABLED_FLAG.exists()
    ack_ok = os.getenv(LIVE_ACK_ENV, "") == REQUIRED_LIVE_ACK
    return yaml_says_live and env_says_live and flag_file_exists and ack_ok


def is_dry_run() -> bool:
    """Inverse of is_live_mode. Backwards compatible API."""
    return not is_live_mode()


def mode() -> str:
    return "live" if is_live_mode() else "dry_run"


def mode_diagnostic() -> dict[str, Any]:
    """Why are we in dry_run (or live)? Used in the boot banner."""
    yaml_v = str(CONFIG.get("bot", {}).get("mode", "dry_run")).lower()
    env_v = os.getenv(EXECUTION_MODE_ENV, "dry_run").lower()
    flag_v = LIVE_ENABLED_FLAG.exists()
    ack_v = os.getenv(LIVE_ACK_ENV, "") == REQUIRED_LIVE_ACK
    eff = "live" if (yaml_v == "live" and env_v == "live" and flag_v and ack_v) else "dry_run"
    missing: list[str] = []
    if yaml_v != "live":
        missing.append("yaml")
    if env_v != "live":
        missing.append("env")
    if not flag_v:
        missing.append("flag_file")
    if not ack_v:
        missing.append("ack")
    return {
        "yaml": yaml_v,
        "env": env_v,
        "flag_file": flag_v,
        "ack_ok": ack_v,
        "effective": eff,
        "missing": missing,
    }


def mask_secret(value: str, *, head: int = 4, tail: int = 4) -> str:
    """Mask a secret for log/display: '1234…wxyz'."""
    if not value:
        return ""
    if len(value) <= head + tail + 1:
        return "***"
    return f"{value[:head]}…{value[-tail:]}"
