"""Structured logger with ANSI colors.

All modules call `get_logger(__name__)` to obtain a logger that writes to
both the console (with per-level color) and a daily-rotating file under
`logs/bot_YYYY-MM-DD.log`. Uses a custom formatter so CRITICAL stands
out in bold red while INFO stays readable on dark terminals.
"""
from __future__ import annotations

import logging
import sys
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from bot.config import PROJECT_ROOT


_RESET = "\x1b[0m"
_COLORS = {
    logging.DEBUG: "\x1b[37m",       # light grey
    logging.INFO: "\x1b[0m",         # default/white
    logging.WARNING: "\x1b[33m",     # yellow
    logging.ERROR: "\x1b[31m",       # red
    logging.CRITICAL: "\x1b[1;31m",  # bold red
}

_LOG_DIR = PROJECT_ROOT / "logs"
_LOG_DIR.mkdir(parents=True, exist_ok=True)

_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_configured = False


class _ColorFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        msg = super().format(record)
        color = _COLORS.get(record.levelno, "")
        return f"{color}{msg}{_RESET}" if color else msg


def _ensure_configured() -> None:
    global _configured
    if _configured:
        return

    today = datetime.now().strftime("%Y-%m-%d")
    log_file = _LOG_DIR / f"bot_{today}.log"

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()

    file_formatter = logging.Formatter(_FORMAT, datefmt=_DATE_FORMAT)
    file_handler = TimedRotatingFileHandler(
        log_file, when="midnight", backupCount=30, encoding="utf-8"
    )
    file_handler.suffix = "%Y-%m-%d"
    file_handler.setFormatter(file_formatter)
    root.addHandler(file_handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(_ColorFormatter(_FORMAT, datefmt=_DATE_FORMAT))
    root.addHandler(console_handler)

    for noisy in ("websockets", "httpx", "apscheduler", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _configured = True


def get_logger(name: str) -> logging.Logger:
    _ensure_configured()
    return logging.getLogger(name)
