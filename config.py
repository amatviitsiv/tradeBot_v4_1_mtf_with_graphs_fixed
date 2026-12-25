from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    return default if raw is None else raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    binance_api_key: str = os.getenv("BINANCE_API_KEY", "")
    binance_api_secret: str = os.getenv("BINANCE_API_SECRET", "")
    binance_testnet: bool = _bool("BINANCE_TESTNET", False)
    symbols: tuple[str, ...] = tuple(
        symbol.strip().upper()
        for symbol in os.getenv("SYMBOLS", "BTCUSDT,ETHUSDT").split(",")
        if symbol.strip()
    )
    telegram_enabled: bool = _bool("TELEGRAM_ENABLED", False)
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()
    ws_receive_timeout_seconds: float = _float("WS_RECEIVE_TIMEOUT_SECONDS", 90.0)
    ws_reconnect_min_seconds: float = _float("WS_RECONNECT_MIN_SECONDS", 2.0)
    ws_reconnect_max_seconds: float = _float("WS_RECONNECT_MAX_SECONDS", 30.0)
    heartbeat_seconds: int = _int("HEARTBEAT_SECONDS", 300)


settings = Settings()
