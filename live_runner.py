"""Бот портфеля: тренд + корзина + спот/фьючерс BTC. По умолчанию paper, ключи не нужны.

    python live_runner.py              # работать постоянно, ребаланс раз в день после 00:05 UTC
    python live_runner.py --once       # показать целевые позиции на сегодня и выйти
    python live_runner.py --status     # состояние виртуального счёта
    python live_runner.py --reset-halt # снять остановку после срабатывания лимита просадки
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import time
from pathlib import Path

import pandas as pd

from binance_rest import BinanceREST
from config import settings
from logger_setup import setup_logging
from telegram_notifier import TelegramNotifier
from tradebot.account import BTC
from tradebot.executor import FuturesExecutor, PaperExecutor, State
from tradebot.portfolio import CARRY, target_weights
from tradebot.replay import BAND
from tradebot.universe import DAY_MS, Feed, rules_from, tradable

logger = logging.getLogger("portfolio")
POLL_SECONDS = 30
AFTER_MIDNIGHT_MS = 5 * 60_000


def now_ms() -> int:
    return int(time.time() * 1000)


class Bot:
    def __init__(self, state_path: Path | None = None) -> None:
        mode = settings.trading_mode
        if mode not in {"paper", "testnet", "live"}:
            raise SystemExit(f"Неизвестный TRADING_MODE={mode}")
        if mode == "live" and not settings.live_confirm:
            raise SystemExit("Для live задайте LIVE_CONFIRM=I_ACCEPT_REAL_LOSSES. Сначала проверьте testnet.")
        self.mode, self.tg = mode, TelegramNotifier()
        self.data = BinanceREST(public=True)
        self.state = State(state_path or Path(f"data/portfolio_{mode}.json"))
        self.feed = Feed(self.data, Path("data/live/funding.pkl"))
        self.private = None if mode == "paper" else BinanceREST()
        self.executor = (PaperExecutor(self.state, settings.paper_equity) if mode == "paper"
                         else FuturesExecutor(self.private, self.state))

    async def connect(self) -> None:
        await self.data.connect()
        if self.private:
            await self.private.connect()

    async def close(self) -> None:
        await self.data.close()
        if self.private:
            await self.private.close()

    async def quotes(self) -> tuple[dict[str, float], float]:
        return await self.data.futures_prices(), await self.data.spot_price(BTC)

    async def targets(self, today_ms: int) -> tuple[dict[str, float], dict]:
        info = await self.data.exchange_info()
        frames = await self.feed.daily(tradable(info, now_ms()), today_ms)
        weights = target_weights(*frames).iloc[-1] * settings.risk_scale
        if not weights.abs().sum() > 0:
            raise RuntimeError("расчёт дал пустой портфель, ничего не меняю")
        return weights[weights != 0].to_dict(), rules_from(info)

    async def rebalance(self, today_ms: int) -> None:
        weights, rules = await self.targets(today_ms)
        prices, spot = await self.quotes()
        self.executor.settle_funding(self.feed, prices, today_ms)
        carry = CARRY if self.executor.carry_supported else 0.0
        sent = await self.executor.rebalance(weights, carry, prices, spot, rules, BAND)
        self.state.data["day"] = today_ms
        self.state.save()
        equity, held = await self.executor.equity(prices, spot), await self.executor.held()
        gross = sum(abs(q) * prices[s] for s, q in held.items()) / equity
        await self.say(f"Ребаланс: ордеров {sent}, позиций {len(held)}, плечо {gross:.2f}, счёт {equity:.2f} USDT")

    async def guard(self, prices: dict[str, float], spot: float) -> None:
        equity = await self.executor.equity(prices, spot)
        peak = max(self.state.data.get("peak", equity), equity)
        if peak != self.state.data.get("peak"):
            self.state.data["peak"] = peak
            self.state.save()
        if equity < peak * (1 - settings.max_drawdown):
            self.state.data["halted"] = True        # сначала запрет, потом закрытие
            self.state.save()
            await self.executor.flatten(prices, spot)
            await self.say(f"ОСТАНОВЛЕН: просадка больше {settings.max_drawdown:.0%}, всё закрыто, счёт {equity:.2f}")

    async def tick(self) -> None:
        prices, spot = await self.quotes()
        if self.state.data.get("halted"):
            if await self.executor.held():          # закрытие могло пройти не полностью
                await self.executor.flatten(prices, spot)
            return
        for event in await self.executor.watch(prices):
            await self.say(event)
        await self.guard(prices, spot)
        today = now_ms() // DAY_MS * DAY_MS
        if (not self.state.data.get("halted") and self.state.data.get("day", 0) < today
                and now_ms() - today >= AFTER_MIDNIGHT_MS):
            await self.rebalance(today)

    async def say(self, text: str) -> None:
        logger.info(text)
        await self.tg.send(f"[{self.mode}] {text}")

    async def run(self) -> None:
        await self.connect()
        failures, beat = 0, time.monotonic()
        try:
            await self.executor.start()
            await self.say("Бот портфеля запущен")
            while True:
                try:
                    await self.tick()
                    failures = 0
                except Exception as exc:
                    failures += 1
                    logger.exception("Ошибка цикла")
                    if failures in {3, 100}:
                        await self.tg.error("Цикл бота", exc)
                if time.monotonic() - beat > settings.heartbeat_seconds:
                    beat = time.monotonic()
                    logger.info("Жив, позиций %s", len(await self.executor.held()))
                await asyncio.sleep(min(POLL_SECONDS * 2 ** min(failures, 4), 300))
        finally:
            await self.close()

    async def once(self) -> None:
        await self.connect()
        try:
            weights, _ = await self.targets(now_ms() // DAY_MS * DAY_MS)
            w = pd.Series(weights).sort_values()
            print((100 * w[w.abs() > 0.0005]).round(2).rename("% счёта").to_string())
            print(f"long {100 * w.clip(lower=0).sum():.0f}%, short {-100 * w.clip(upper=0).sum():.0f}%; "
                  f"плюс спот BTC {CARRY:.0%} и такой же шорт фьючерса")
        finally:
            await self.close()

    async def status(self) -> None:
        await self.connect()
        try:
            prices, spot = await self.quotes()
            equity = await self.executor.equity(prices, spot)
            print(f"счёт {equity:.2f} USDT, максимум {self.state.data.get('peak', equity):.2f}, "
                  f"остановлен: {bool(self.state.data.get('halted'))}")
            for s, q in sorted((await self.executor.held()).items(), key=lambda x: -abs(x[1] * prices[x[0]])):
                print(f"  {s:14s} {q * prices[s]:+10.2f} USDT")
        finally:
            await self.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--reset-halt", action="store_true")
    args = parser.parse_args()
    setup_logging(log_file="portfolio.log", level=getattr(logging, settings.log_level, logging.INFO))
    bot = Bot()
    if args.reset_halt:
        bot.state.data.pop("halted", None)
        bot.state.data.pop("peak", None)
        bot.state.save()
        print("Остановка снята, максимум счёта начнётся заново")
        return
    try:
        asyncio.run(bot.once() if args.once else bot.status() if args.status else bot.run())
    except KeyboardInterrupt:
        logger.info("Остановлен пользователем")


if __name__ == "__main__":
    main()
