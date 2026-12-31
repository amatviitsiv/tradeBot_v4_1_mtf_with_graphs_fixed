"""Список торгуемых фьючерсов и дневная история для живого бота (публичный REST)."""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

import pandas as pd

from tradebot.account import Rules
from tradebot.portfolio import HISTORY_DAYS, MAJORS

logger = logging.getLogger(__name__)
DAY_MS = 86_400_000
FUNDING_DAYS = 200      # глубже funding на последние веса почти не влияет
STABLE = {"USDCUSDT", "BUSDUSDT", "TUSDUSDT", "FDUSDUSDT", "USDPUSDT", "BTCDOMUSDT", "DEFIUSDT", "BTCSTUSDT"}


def excluded(info: dict[str, Any]) -> set[str]:
    """Стейблкоины, индексы и фьючерсы не на криптовалюту."""
    return STABLE | {s["symbol"] for s in info["symbols"] if s.get("underlyingType") != "COIN"}


def rules_from(info: dict[str, Any]) -> dict[str, Rules]:
    out = {}
    for s in info["symbols"]:
        f = {x["filterType"]: x for x in s["filters"]}
        step = max(float(f["LOT_SIZE"]["stepSize"]), float(f.get("MARKET_LOT_SIZE", f["LOT_SIZE"])["stepSize"]))
        out[s["symbol"]] = Rules(step or 1e-8, float(f.get("MIN_NOTIONAL", {}).get("notional", 5)))
    return out


def tradable(info: dict[str, Any], now_ms: int) -> list[str]:
    """Без монет, у которых уже назначено снятие с торгов в ближайшие 3 дня."""
    bad = excluded(info)
    return [s["symbol"] for s in info["symbols"]
            if s["contractType"] == "PERPETUAL" and s["quoteAsset"] == "USDT" and s["status"] == "TRADING"
            and s["symbol"] not in bad and s.get("deliveryDate", 1 << 62) > now_ms + 3 * DAY_MS]


class Feed:
    def __init__(self, rest: Any, cache: Path) -> None:
        self.rest, self.cache = rest, cache
        self.rates: dict[str, pd.Series] = pd.read_pickle(cache) if cache.exists() else {}

    async def daily(self, symbols: list[str], today_ms: int) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        gate = asyncio.Semaphore(8)

        async def one(symbol: str) -> tuple[str, list[Any]]:
            async with gate:
                return symbol, await self.rest.klines(symbol, "1d", HISTORY_DAYS + 1)

        close, turnover = {}, {}
        for symbol, rows in await asyncio.gather(*(one(s) for s in symbols)):
            rows = [r for r in rows if r[0] < today_ms and float(r[5]) > 0]
            days = pd.to_datetime([r[0] for r in rows], unit="ms")
            close[symbol] = pd.Series([float(r[4]) for r in rows], days)
            turnover[symbol] = pd.Series([float(r[7]) for r in rows], days)
        c, q = pd.DataFrame(close).sort_index(), pd.DataFrame(turnover).sort_index()
        last = pd.Timestamp(today_ms - DAY_MS, unit="ms")
        if c.index[-1] != last or c.loc[last].notna().mean() < 0.95 or c.loc[last, list(MAJORS)].isna().any():
            raise RuntimeError("биржа ещё не отдала все закрытые дневные свечи")
        # Funding нужен только монетам, которые хоть раз могли попасть в топ-80.
        rank = q.rolling(30, min_periods=20).mean().rank(axis=1, ascending=False)
        need = [s for s in c if rank[s].min() <= 80 or s in MAJORS]
        c, q = c[need], q[need]
        await self._update_rates(need, today_ms)
        daily = {s: self.rates[s].groupby(pd.to_datetime(self.rates[s].index - 1, unit="ms").floor("D")).sum()
                 for s in need if len(self.rates[s])}
        return c, q, pd.DataFrame(daily).reindex(index=c.index, columns=c.columns).fillna(0)

    async def _update_rates(self, symbols: list[str], today_ms: int) -> None:
        """Лимит биржи 500 запросов за 5 минут, идём не быстрее 1.5 в секунду."""
        started, sent = time.monotonic(), 0
        for symbol in symbols:
            old = self.rates.get(symbol, pd.Series(dtype=float))
            since = int(old.index[-1]) + 1 if len(old) else today_ms - FUNDING_DAYS * DAY_MS
            while since < today_ms:
                await asyncio.sleep(max(0.0, sent / 1.5 - (time.monotonic() - started)))
                rows = await self.rest.funding(symbol, since, 1000)
                sent += 1
                if rows:
                    old = pd.concat([old, pd.Series([float(r["fundingRate"]) for r in rows],
                                                    [int(r["fundingTime"]) for r in rows])])
                    since = int(old.index[-1]) + 1
                if len(rows) < 1000:
                    break
            self.rates[symbol] = old[old.index > today_ms - FUNDING_DAYS * DAY_MS]
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        pd.to_pickle(self.rates, self.cache)
        logger.info("Funding обновлён: %s монет, %s запросов, %.0f с", len(symbols), sent, time.monotonic() - started)

    def rate_since(self, symbol: str, since_ms: int, until_ms: int) -> float:
        r = self.rates.get(symbol)
        return 0.0 if r is None else float(r[(r.index > since_ms) & (r.index <= until_ms)].sum())
