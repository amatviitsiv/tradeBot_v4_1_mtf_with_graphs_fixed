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
    """Minimal Binance USDT-M REST gateway without strategy logic."""

    def __init__(self, max_retries: int = 5, *, public: bool = False) -> None:
        """public: только рыночные данные основной биржи, без ключей (сигналы считаем по ним всегда)."""
        self.public = public
        self.max_retries = max_retries
        self.client: AsyncClient | None = None

    async def connect(self) -> None:
        self.spot_url = ("https://demo-api.binance.com/api" if settings.binance_testnet and not self.public
                         else "https://api.binance.com/api")
        AsyncClient.FUTURES_TESTNET_URL = "https://demo-fapi.binance.com/fapi"
        self.client = await AsyncClient.create(
            api_key=None if self.public else settings.binance_api_key or None,
            api_secret=None if self.public else settings.binance_api_secret or None,
            testnet=settings.binance_testnet and not self.public,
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

    async def klines_since(self, symbol: str, interval: str, start_ms: int) -> list[Any]:
        return await self._call(
            self._require_client().futures_klines,
            symbol=symbol.upper(), interval=interval, startTime=start_ms, limit=1500,
        )

    async def funding(self, symbol: str, start_ms: int | None = None, limit: int = 100) -> list[Any]:
        params: dict[str, Any] = {"symbol": symbol.upper(), "limit": limit}
        if start_ms is not None:
            params["startTime"] = start_ms
        return await self._call(self._require_client().futures_funding_rate, **params)

    async def futures_prices(self) -> dict[str, float]:
        rows = await self._call(self._require_client().futures_symbol_ticker)
        return {r["symbol"]: float(r["price"]) for r in rows}

    async def spot_price(self, symbol: str) -> float:
        return float((await self._call(self._require_client().get_symbol_ticker, symbol=symbol))["price"])

    async def signed(self, method: str, path: str, **params: Any) -> Any:
        """Подписанный запрос БЕЗ повторов: слепой повтор ордера открыл бы вторую позицию."""
        client = self._require_client()
        # v1 этих двух путей биржа отключила, а python-binance 1.0.19 не знает про v3.
        version = "v3" if path in {"account", "positionRisk"} else "v1"
        base = client.FUTURES_TESTNET_URL if client.testnet else client.FUTURES_URL
        return await client._request(method, f"{base}/{version}/{path}", True, True, data=params)

    async def signed_spot(self, method: str, path: str, **params: Any) -> Any:
        """То же для спота, тоже без повторов."""
        return await self._require_client()._request(method, f"{self.spot_url}/v3/{path}", True, True, data=params)
