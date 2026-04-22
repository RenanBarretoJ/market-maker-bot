"""Configuration loader.

Merges `config.yaml` (strategy parameters, wired into code) with `.env`
(secrets, never committed). Exposes a single `Config` singleton used
across the bot so every module reads the same snapshot of parameters.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _as_decimal(value: Any) -> Decimal:
    return Decimal(str(value))


@dataclass
class PricingConfig:
    gamma: Decimal
    k: Decimal
    min_spread: Decimal
    max_spread: Decimal
    tick_size: Decimal
    default_ttl_hours: Decimal


@dataclass
class InventoryConfig:
    target: Decimal
    max_position: Decimal
    base_order_size: Decimal
    min_order_size: Decimal
    skew_scale: Decimal


@dataclass
class VolatilityConfig:
    window_seconds: int
    min_sigma: Decimal
    max_sigma: Decimal


@dataclass
class RiskConfig:
    daily_loss_limit: Decimal
    max_drawdown: Decimal
    max_inventory_usd: Decimal
    max_latency_ms: int
    cooldown_seconds: int


@dataclass
class PolymarketConfig:
    ws_url: str
    rest_url: str
    reconnect_delay_seconds: int
    max_reconnect_attempts: int
    markets: list[str]
    api_key: str = ""
    api_secret: str = ""
    api_passphrase: str = ""
    private_key: str = ""
    funder_address: str = ""


@dataclass
class DatabaseConfig:
    sqlite_path: Path
    sync_interval_seconds: int
    supabase_url: str = ""
    supabase_service_role_key: str = ""


@dataclass
class LoggingConfig:
    level: str
    directory: Path
    rotation: str


@dataclass
class TelegramConfig:
    enabled: bool
    bot_token: str = ""
    chat_id: str = ""


@dataclass
class DashboardConfig:
    host: str
    port: int


@dataclass
class BotConfig:
    loop_interval_seconds: float
    quote_refresh_seconds: float
    base_currency: str


@dataclass
class Config:
    mode: str
    bot: BotConfig
    pricing: PricingConfig
    inventory: InventoryConfig
    volatility: VolatilityConfig
    risk: RiskConfig
    polymarket: PolymarketConfig
    database: DatabaseConfig
    logging: LoggingConfig
    telegram: TelegramConfig
    dashboard: DashboardConfig
    project_root: Path = field(default_factory=lambda: PROJECT_ROOT)

    @property
    def is_dry_run(self) -> bool:
        return self.mode.lower() == "dry_run"


def load_config(config_path: Path | str | None = None) -> Config:
    """Load YAML config + .env secrets into a single typed Config."""
    load_dotenv(PROJECT_ROOT / ".env")

    path = Path(config_path) if config_path else PROJECT_ROOT / "config.yaml"
    with path.open("r", encoding="utf-8") as f:
        raw: dict[str, Any] = yaml.safe_load(f)

    pricing = PricingConfig(
        gamma=_as_decimal(raw["pricing"]["gamma"]),
        k=_as_decimal(raw["pricing"]["k"]),
        min_spread=_as_decimal(raw["pricing"]["min_spread"]),
        max_spread=_as_decimal(raw["pricing"]["max_spread"]),
        tick_size=_as_decimal(raw["pricing"]["tick_size"]),
        default_ttl_hours=_as_decimal(raw["pricing"]["default_ttl_hours"]),
    )
    inventory = InventoryConfig(
        target=_as_decimal(raw["inventory"]["target"]),
        max_position=_as_decimal(raw["inventory"]["max_position"]),
        base_order_size=_as_decimal(raw["inventory"]["base_order_size"]),
        min_order_size=_as_decimal(raw["inventory"]["min_order_size"]),
        skew_scale=_as_decimal(raw["inventory"]["skew_scale"]),
    )
    volatility = VolatilityConfig(
        window_seconds=int(raw["volatility"]["window_seconds"]),
        min_sigma=_as_decimal(raw["volatility"]["min_sigma"]),
        max_sigma=_as_decimal(raw["volatility"]["max_sigma"]),
    )
    risk = RiskConfig(
        daily_loss_limit=_as_decimal(raw["risk"]["daily_loss_limit"]),
        max_drawdown=_as_decimal(raw["risk"]["max_drawdown"]),
        max_inventory_usd=_as_decimal(raw["risk"]["max_inventory_usd"]),
        max_latency_ms=int(raw["risk"]["max_latency_ms"]),
        cooldown_seconds=int(raw["risk"]["cooldown_seconds"]),
    )
    polymarket = PolymarketConfig(
        ws_url=raw["polymarket"]["ws_url"],
        rest_url=raw["polymarket"]["rest_url"],
        reconnect_delay_seconds=int(raw["polymarket"]["reconnect_delay_seconds"]),
        max_reconnect_attempts=int(raw["polymarket"]["max_reconnect_attempts"]),
        markets=list(raw["polymarket"].get("markets") or []),
        api_key=os.getenv("POLYMARKET_API_KEY", ""),
        api_secret=os.getenv("POLYMARKET_API_SECRET", ""),
        api_passphrase=os.getenv("POLYMARKET_API_PASSPHRASE", ""),
        private_key=os.getenv("POLYMARKET_PRIVATE_KEY", ""),
        funder_address=os.getenv("POLYMARKET_FUNDER_ADDRESS", ""),
    )
    database = DatabaseConfig(
        sqlite_path=PROJECT_ROOT / raw["database"]["sqlite_path"],
        sync_interval_seconds=int(raw["database"]["sync_interval_seconds"]),
        supabase_url=os.getenv("SUPABASE_URL", ""),
        supabase_service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""),
    )
    logging_cfg = LoggingConfig(
        level=raw["logging"]["level"],
        directory=PROJECT_ROOT / raw["logging"]["directory"],
        rotation=raw["logging"]["rotation"],
    )
    telegram = TelegramConfig(
        enabled=bool(raw["telegram"].get("enabled", False)),
        bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
        chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
    )
    dashboard = DashboardConfig(
        host=raw["dashboard"]["host"],
        port=int(raw["dashboard"]["port"]),
    )
    bot = BotConfig(
        loop_interval_seconds=float(raw["bot"]["loop_interval_seconds"]),
        quote_refresh_seconds=float(raw["bot"]["quote_refresh_seconds"]),
        base_currency=str(raw["bot"]["base_currency"]),
    )

    return Config(
        mode=str(raw.get("mode", "dry_run")),
        bot=bot,
        pricing=pricing,
        inventory=inventory,
        volatility=volatility,
        risk=risk,
        polymarket=polymarket,
        database=database,
        logging=logging_cfg,
        telegram=telegram,
        dashboard=dashboard,
    )


_cached: Config | None = None


def get_config(reload: bool = False) -> Config:
    """Return a cached config; call with reload=True after editing config.yaml."""
    global _cached
    if _cached is None or reload:
        _cached = load_config()
    return _cached
