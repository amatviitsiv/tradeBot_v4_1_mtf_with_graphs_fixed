"""СТАРЫЙ часовой бот (убыточен на 2026 году, оставлен для справки). По умолчанию paper: реальные цены, виртуальный счёт, без ключей.

    python hourly_runner.py            # работать постоянно
    python hourly_runner.py --once     # один раз показать режим и сигнал по каждой монете
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import time
from pathlib import Path
from typing import Any

import pandas as pd

from binance_rest import BinanceREST
from binance_ws_manager import BinanceWSManager
from config import settings
from logger_setup import setup_logging
from telegram_notifier import TelegramNotifier
from tradebot.broker import FuturesBroker, PaperBroker, Position, Store
from tradebot.data_loader import KLINE_COLS
from tradebot.features import HOUR_MS
from tradebot.risk import RiskLimits, size_position
from tradebot.strategy import EXIT, prepare

logger = logging.getLogger("live")


def now_ms() -> int:
    return int(time.time() * 1000)


def closed_hours(rows: list[Any], hour_start: int) -> pd.DataFrame:
    """Свечи REST -> DataFrame; текущая незакрытая свеча отбрасывается."""
    df = pd.DataFrame(rows, columns=KLINE_COLS)
    df["open_time"] = df["open_time"].astype("int64")
    df = df[df["open_time"] < hour_start]
    cols = ["open", "high", "low", "close", "volume", "taker_base"]
    return pd.concat([df["open_time"], df[cols].astype(float)], axis=1).reset_index(drop=True)


class Bot:
    def __init__(self) -> None:
        mode = settings.trading_mode
        if mode not in {"paper", "testnet", "live"}:
            raise SystemExit(f"Неизвестный TRADING_MODE={mode}")
        if mode == "live" and not settings.live_confirm:
            raise SystemExit("Для live задайте LIVE_CONFIRM=I_ACCEPT_REAL_LOSSES. См. README: "
                             "на 2026 году стратегия была убыточной.")
        self.rest, self.tg = BinanceREST(), TelegramNotifier()
        self.store = Store(Path(f"data/hourly_state_{mode}.json"))
        self.limits = RiskLimits(risk_per_trade=settings.risk_per_trade)
        self.broker = (PaperBroker(self.rest, self.store, settings.paper_equity) if mode == "paper"
                       else FuturesBroker(self.rest, self.store))
        self.prices: dict[str, float] = {}

    async def snapshot(self, hour_start: int) -> dict[str, pd.Series]:
        """Последняя закрытая свеча каждой монеты с режимом и сигналом."""
        names = list(dict.fromkeys(["BTCUSDT", *settings.symbols]))
        rows = await asyncio.gather(*(self.rest.klines(s, "1h", 1500) for s in names))
        hours = {s: closed_hours(r, hour_start) for s, r in zip(names, rows)}
        out = {}
        for s in settings.symbols:
            funding = pd.DataFrame([(int(r["fundingTime"]), float(r["fundingRate"]))
                                    for r in await self.rest.funding(s)], columns=["time", "rate"])
            last = prepare(hours[s], funding, hours["BTCUSDT"]).iloc[-1]
            if last["open_time"] != hour_start - HOUR_MS or hours["BTCUSDT"]["open_time"].iloc[-1] != last["open_time"]:
                raise RuntimeError(f"{s}: биржа ещё не отдала закрытую свечу")
            out[s] = last
        return out

    async def on_hour(self, hour_start: int) -> None:
        snap = await self.snapshot(hour_start)
        logger.info("Режимы: %s", ", ".join(f"{s[:-4]}={r['regime']}" for s, r in snap.items()))
        equity = await self.broker.equity()
        peak = self.store.extra["peak"] = max(self.store.extra.get("peak", equity), equity)
        self.store.save()
        if equity < peak * (1 - settings.max_drawdown):
            await self.say(f"Просадка больше {settings.max_drawdown:.0%}: новых входов нет")
            return
        hits = sorted((r for r in snap.items() if r[1]["side"] != 0), key=lambda r: -r[1]["vol_z"])
        for symbol, r in hits:
            side, price = int(r["side"]), self.prices.get(symbol, float(r["close"]))
            opened = [(p.symbol, p.side, p.notional) for p in self.store.positions.values()]
            notional = size_position(equity, price, r["atr"] * EXIT.sl, side, symbol, opened, self.limits)
            if notional <= 0:
                logger.info("%s: сигнал %s пропущен лимитами", symbol, r["rule"])
                continue
            p = Position(symbol, side, notional / price, price, float(r["atr"]), now_ms(),
                         str(r["regime"]), str(r["rule"]), f"{symbol[:6]}{hour_start // 1000}")
            if await self.broker.open(p, price):
                await self.say(f"ВХОД {symbol} {'LONG' if side > 0 else 'SHORT'} @ {p.entry:g} "
                               f"SL {p.stop:g} TP {p.target:g} ({p.rule}, {p.regime})")

    async def on_message(self, _stream: str, data: dict[str, Any]) -> None:
        if data.get("e") == "kline":
            symbol, price = data["s"], float(data["k"]["c"])
            self.prices[symbol] = price
            for event in await self.broker.on_price(symbol, price, now_ms()):
                await self.say(event)

    async def say(self, text: str) -> None:
        logger.info(text)
        await self.tg.send(f"[{settings.trading_mode}] {text}")

    async def run(self) -> None:
        await self.rest.connect()
        await self.broker.start()
        ws = BinanceWSManager([f"{s}@kline_1m" for s in settings.symbols], self.on_message)
        await ws.start()
        await self.tg.startup(settings.trading_mode)
        # Сигнал часа, начавшегося до запуска, уже устарел: ждём следующего.
        done, failures = now_ms() // HOUR_MS, 0
        beat = time.monotonic()
        try:
            while True:
                await asyncio.sleep(5)
                try:
                    for event in await self.broker.sync(now_ms()):
                        await self.say(event)
                    hour = now_ms() // HOUR_MS
                    if hour > done and now_ms() % HOUR_MS > 3_000:
                        if now_ms() % HOUR_MS > 600_000:
                            done = hour             # проспали 10 минут: вход уже не тот
                            continue
                        await self.on_hour(hour * HOUR_MS)
                        done = hour
                    failures = 0
                except Exception as exc:
                    failures += 1
                    logger.exception("Ошибка цикла")
                    if failures in {3, 50}:
                        await self.tg.error("Цикл бота", exc)
                if time.monotonic() - beat > settings.heartbeat_seconds:
                    beat = time.monotonic()
                    logger.info("Жив: позиций %s, цен %s", len(self.store.positions), len(self.prices))
        finally:
            await ws.stop()
            await self.rest.close()

    async def once(self) -> None:
        await self.rest.connect()
        try:
            for s, r in (await self.snapshot(now_ms() // HOUR_MS * HOUR_MS)).items():
                print(f"{s:9s} {r['regime']:10s} close={r['close']:<10g} side={int(r['side']):+d} {r['rule']}")
        finally:
            await self.rest.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    setup_logging(level=getattr(logging, settings.log_level, logging.INFO))
    try:
        asyncio.run(Bot().once() if args.once else Bot().run())
    except KeyboardInterrupt:
        logger.info("Остановлен пользователем")


if __name__ == "__main__":
    main()
