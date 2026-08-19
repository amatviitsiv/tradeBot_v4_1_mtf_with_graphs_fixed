"""Infrastructure-only market-data monitor.

It does not create, modify or close orders. This is the clean base for the new research direction.
"""
from __future__ import annotations

import asyncio
import logging
import signal
import time
from typing import Any

from binance_rest import BinanceREST
from binance_ws_manager import BinanceWSManager
from config import settings
from logger_setup import setup_logging
from telegram_notifier import TelegramNotifier

logger = logging.getLogger(__name__)


class MarketDataMonitor:
    def __init__(self) -> None:
        self.rest = BinanceREST()
        self.telegram = TelegramNotifier()
        self.stop_event = asyncio.Event()
        self.message_count = 0
        self.last_trade_price: dict[str, float] = {}
        streams = [f"{symbol.lower()}@aggTrade" for symbol in settings.symbols]
        self.ws = BinanceWSManager(streams, self.on_message)

    async def on_message(self, stream: str, data: dict[str, Any]) -> None:
        self.message_count += 1
        if data.get("e") == "aggTrade":
            symbol = str(data.get("s", ""))
            try:
                self.last_trade_price[symbol] = float(data["p"])
            except (KeyError, TypeError, ValueError):
                logger.debug("[DATA] malformed aggTrade: %s", data)

    async def heartbeat_loop(self) -> None:
        while not self.stop_event.is_set():
            await asyncio.sleep(settings.heartbeat_seconds)
            logger.info(
                "[HEARTBEAT] messages=%s prices=%s",
                self.message_count,
                self.last_trade_price,
            )

    async def run(self) -> None:
        await self.rest.connect()
        server_time = await self.rest.server_time()
        drift_ms = int(time.time() * 1000) - server_time
        logger.info("[REST] connected; server time drift=%sms", drift_ms)
        await self.ws.start()
        await self.telegram.startup("market-data monitor / no trading")
        heartbeat = asyncio.create_task(self.heartbeat_loop(), name="heartbeat")
        try:
            await self.stop_event.wait()
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            await self.ws.stop()
            await self.rest.close()
            await self.telegram.shutdown()


def _install_signal_handlers(monitor: MarketDataMonitor) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, monitor.stop_event.set)
        except NotImplementedError:
            pass


async def async_main() -> None:
    monitor = MarketDataMonitor()
    _install_signal_handlers(monitor)
    await monitor.run()


def main() -> None:
    level = getattr(logging, settings.log_level, logging.INFO)
    setup_logging(level=level)
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
