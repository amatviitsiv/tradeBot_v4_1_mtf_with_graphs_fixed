from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

import aiohttp

from config import settings

logger = logging.getLogger(__name__)
MessageCallback = Callable[[str, dict[str, Any]], Awaitable[None]]


class BinanceWSManager:
    BASE_URL = "wss://fstream.binance.com/stream"

    def __init__(self, streams: Iterable[str], on_message: MessageCallback) -> None:
        self.streams = tuple(dict.fromkeys(s.lower() for s in streams))
        if not self.streams:
            raise ValueError("At least one stream is required")
        self.on_message = on_message
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None

    async def start(self) -> None:
        if self._task is None:
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name="binance-public-ws")

    async def stop(self) -> None:
        self._stop.set()
        if self._ws is not None:
            await self._ws.close()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _run(self) -> None:
        delay = settings.ws_reconnect_min_seconds
        url = f"{self.BASE_URL}?streams={'/'.join(self.streams)}"
        while not self._stop.is_set():
            try:
                if self._session is None or self._session.closed:
                    self._session = aiohttp.ClientSession()
                logger.info("[WS] connecting: %s streams", len(self.streams))
                async with self._session.ws_connect(url, heartbeat=30) as ws:
                    self._ws = ws
                    delay = settings.ws_reconnect_min_seconds
                    logger.info("[WS] connected")
                    while not self._stop.is_set():
                        message = await asyncio.wait_for(
                            ws.receive(), timeout=settings.ws_receive_timeout_seconds
                        )
                        if message.type == aiohttp.WSMsgType.TEXT:
                            payload = json.loads(message.data)
                            stream = str(payload.get("stream", ""))
                            data = payload.get("data", payload)
                            if isinstance(data, dict):
                                await self.on_message(stream, data)
                        elif message.type in {
                            aiohttp.WSMsgType.CLOSE,
                            aiohttp.WSMsgType.CLOSED,
                            aiohttp.WSMsgType.ERROR,
                        }:
                            break
            except asyncio.CancelledError:
                break
            except Exception:
                if not self._stop.is_set():
                    logger.exception("[WS] connection failed")
            finally:
                self._ws = None
            if not self._stop.is_set():
                await asyncio.sleep(delay)
                delay = min(delay * 2, settings.ws_reconnect_max_seconds)
