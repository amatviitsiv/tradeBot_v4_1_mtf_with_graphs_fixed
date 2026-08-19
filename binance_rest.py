from __future__ import annotations

import asyncio
import logging
import random
from typing import Any, Awaitable, Callable, TypeVar

from binance import AsyncClient
from binance.exceptions import BinanceAPIException, BinanceRequestException

from config import settings

logger = logging.getLogger(__name__)
T = TypeVar("T")


class BinanceREST:
    """Minimal Binance USDT-M REST gateway without strategy/order logic."""

    def __init__(self, max_retries: int = 5) -> None:
        self.max_retries = max_retries
        self.client: AsyncClient | None = None

    async def connect(self) -> None:
        self.client = await AsyncClient.create(
            api_key=settings.binance_api_key or None,
            api_secret=settings.binance_api_secret or None,
            testnet=settings.binance_testnet,
        )
        await self.ping()

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close_connection()
            self.client = None

    async def _call(self, fn: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any) -> T:
        for attempt in range(1, self.max_retries + 1):
            try:
                return await fn(*args, **kwargs)
            except (BinanceAPIException, BinanceRequestException, asyncio.TimeoutError) as exc:
                if attempt >= self.max_retries:
                    raise
                delay = min(2 ** (attempt - 1), 10) + random.random() * 0.25
                logger.warning("[REST] attempt %s failed: %s; retry in %.2fs", attempt, exc, delay)
                await asyncio.sleep(delay)
        raise RuntimeError("unreachable")

    def _require_client(self) -> AsyncClient:
        if self.client is None:
            raise RuntimeError("BinanceREST is not connected")
        return self.client

    async def ping(self) -> None:
        client = self._require_client()
        await self._call(client.futures_ping)

    async def server_time(self) -> int:
        client = self._require_client()
        result = await self._call(client.futures_time)
        return int(result["serverTime"])

    async def exchange_info(self) -> dict[str, Any]:
        return await self._call(self._require_client().futures_exchange_info)

    async def klines(self, symbol: str, interval: str, limit: int = 500) -> list[Any]:
        return await self._call(
            self._require_client().futures_klines,
            symbol=symbol.upper(), interval=interval, limit=limit,
        )

    async def account_balance(self) -> list[dict[str, Any]]:
        if not settings.has_private_api_credentials:
            raise RuntimeError("Private API credentials are not configured")
        return await self._call(self._require_client().futures_account_balance)
