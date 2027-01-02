"""Бот портфеля: тренд + корзина + спот/фьючерс BTC. По умолчанию paper, ключи не нужны.

    python live_runner.py              # работать постоянно, ребаланс раз в день после 00:05 UTC
    python live_runner.py --once       # показать целевые позиции на сегодня и выйти
    python live_runner.py --status     # счёт, прибыль по позициям, спот, funding и комиссии
    python live_runner.py --force-rebalance # ребаланс при следующем запуске, не дожидаясь ночи
    python live_runner.py --reset-halt # снять остановку после срабатывания лимита просадки
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import re
import time
from pathlib import Path

import pandas as pd

from binance_rest import BinanceREST
from config import settings
from logger_setup import setup_logging
from telegram_notifier import TelegramNotifier
from tradebot.account import BTC, Account
from tradebot.executor import FuturesExecutor, PaperExecutor, State
from tradebot.portfolio import CARRY, target_weights
from tradebot.replay import BAND
from tradebot.universe import DAY_MS, Feed, rules_from, tradable

logger = logging.getLogger("portfolio")
POLL_SECONDS = 30
AFTER_MIDNIGHT_MS = 5 * 60_000


def now_ms() -> int:
    return int(time.time() * 1000)


def status_text(equity: float, state: dict, positions: list[tuple[str, float, float]], prices: dict[str, float],
                spot: float, account: Account | None, start: float, spot_btc: float = 0.0,
                compact: bool = False) -> str:
    """Отчёт --status. account есть только у виртуального счёта; строки «Из чего сложилось» дают итог точно.

    compact: таблица без цен, чтобы строка помещалась на экран телефона.
    """
    peak = max(state.get("peak", equity), equity)
    lines = [f"Счёт {equity:.2f} USDT, просадка от максимума {1 - equity / peak:.2%} "
             f"(остановка при {settings.max_drawdown:.0%}), "
             f"{'ОСТАНОВЛЕН' if state.get('halted') else 'работает'}"]
    if state.get("day"):
        lines.append(f"Последний ребаланс: {pd.Timestamp(state['day'], unit='ms'):%Y-%m-%d}")
    rows = [(s, q, entry, prices.get(s, entry)) for s, q, entry in positions]
    unrealized = sum(q * (px - entry) for _, q, entry, px in rows)
    if account:
        total = equity - start
        lines += ["", f"Итого с начала: {total:+.2f} USDT ({total / start:+.2%}). Из чего сложилось:",
                  f"  открытые фьючерсы           {unrealized:+10.2f}",
                  f"  спот BTC и закрытые сделки  {total - unrealized - account.funding + account.costs:+10.2f}",
                  f"  funding                     {account.funding:+10.2f}",
                  f"  комиссии и проскальзывание  {-account.costs:+10.2f}"]
        spot_btc = account.spot
    if spot_btc:
        short = -sum(q for s, q, _ in positions if s == BTC)
        lines += ["", f"Спот BTC: {spot_btc:.5f} BTC = {spot_btc * spot:.2f} USDT, шорт фьючерса "
                      f"{short:.3f} BTC, разница {(spot_btc - short) * spot:+.2f} USDT"]
    if compact:
        lines += ["", f"{'монета':<12}{'':<2}{'размер':>7}{'прибыль':>8}{'ход':>7}"]
    else:
        lines += ["", f"Фьючерсы, позиций {len(rows)}:", f"  {'монета':<14}{'':<6}{'размер':>10}{'вход':>13}{'цена':>13}{'прибыль':>10}{'ход':>8}"]
    for s, q, entry, px in sorted(rows, key=lambda r: -abs(r[1] * r[3])):
        move = (px / entry - 1) * (1 if q > 0 else -1)
        if compact:
            lines.append(f"{s.removesuffix('USDT')[:11]:<12}{'L' if q > 0 else 'S':<2}{abs(q) * px:>7.0f}"
                         f"{q * (px - entry):>+8.2f}{move:>+7.1%}")
            continue
        lines.append(f"  {s:<14}{'long' if q > 0 else 'short':<6}{abs(q) * px:>10.2f}{entry:>13.6g}{px:>13.6g}"
                     f"{q * (px - entry):>+10.2f}{move:>+8.1%}")
    return "\n".join(lines)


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
                         else FuturesExecutor(self.private, self.state, settings.spot_budget))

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
        await self.say(f"Ребаланс: ордеров {sent}, позиций {len(held)}, плечо {gross:.2f}, счёт {equity:.2f} USDT",
                       await self.report(prices, spot))

    async def report(self, prices: dict[str, float], spot: float, compact: bool = True) -> str:
        return status_text(await self.executor.equity(prices, spot), self.state.data, await self.executor.positions(),
                           prices, spot, getattr(self.executor, "account", None), settings.paper_equity,
                           0.0 if self.mode == "paper" else self.executor.spot.btc, compact)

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
            if not await self.executor.flat():      # закрытие могло пройти не полностью
                await self.executor.flatten(prices, spot)
            return
        for event in await self.executor.watch(prices):
            await self.say(event)
        await self.guard(prices, spot)
        today = now_ms() // DAY_MS * DAY_MS
        if (not self.state.data.get("halted") and self.state.data.get("day", 0) < today
                and now_ms() - today >= AFTER_MIDNIGHT_MS):
            await self.rebalance(today)

    async def say(self, text: str, report: str = "") -> None:
        """В лог идёт только text, в Telegram ещё и отчёт: шапка текстом, позиции таблицей."""
        logger.info(text)
        head, _, table = report.rpartition("\n\n")
        head = re.sub(r" {2,}", " ", head)
        await self.tg.send(f"[{self.mode}] {text}" + (f"\n\n{head}" if head else ""), table)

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
            print(await self.report(prices, spot, compact=False))
        finally:
            await self.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--reset-halt", action="store_true")
    parser.add_argument("--force-rebalance", action="store_true")
    args = parser.parse_args()
    setup_logging(log_file="portfolio.log", level=getattr(logging, settings.log_level, logging.INFO))
    bot = Bot()
    if args.force_rebalance:
        bot.state.data["day"] = 0
        bot.state.save()
        print("Ребаланс пройдёт сразу после запуска бота. Бот в этот момент должен быть остановлен")
        return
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
