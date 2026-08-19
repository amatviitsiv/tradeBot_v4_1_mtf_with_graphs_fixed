from __future__ import annotations

import os
from pathlib import Path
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


def _path(name: str, default: Path) -> Path:
    raw = os.getenv(name, "").strip()
    return Path(raw).expanduser().resolve() if raw else default.resolve()


@dataclass(frozen=True)
class Settings:
    project_root: Path = Path(__file__).resolve().parent
    data_root: Path = _path("DATA_ROOT", Path(__file__).resolve().parent / "data")
    historical_years: tuple[int, ...] = tuple(
        int(value.strip())
        for value in os.getenv("HISTORICAL_YEARS", "2022,2023,2024,2025").split(",")
        if value.strip().isdigit()
    )
    binance_api_key: str = os.getenv("BINANCE_API_KEY", "")
    binance_api_secret: str = os.getenv("BINANCE_API_SECRET", "")
    binance_testnet: bool = _bool("BINANCE_TESTNET", False)
    symbols: tuple[str, ...] = tuple(
        s.strip().upper() for s in os.getenv("SYMBOLS", "BTCUSDT").split(",") if s.strip()
    )
    telegram_enabled: bool = _bool("TELEGRAM_ENABLED", False)
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()
    ws_receive_timeout_seconds: float = _float("WS_RECEIVE_TIMEOUT_SECONDS", 90.0)
    ws_reconnect_min_seconds: float = _float("WS_RECONNECT_MIN_SECONDS", 2.0)
    ws_reconnect_max_seconds: float = _float("WS_RECONNECT_MAX_SECONDS", 30.0)
    heartbeat_seconds: int = _int("HEARTBEAT_SECONDS", 300)

    @property
    def has_private_api_credentials(self) -> bool:
        return bool(self.binance_api_key and self.binance_api_secret)


settings = Settings()
