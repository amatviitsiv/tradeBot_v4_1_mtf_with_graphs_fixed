"""Целевые позиции портфеля. Один и тот же код для прогона по истории и живого бота.

Вход: дневные таблицы (строка = закрытый день UTC, колонка = фьючерс): закрытие, оборот в USDT
и сумма funding за день. Выход: доля счёта в каждой монете (+ long, - short) на следующий день.

ТРЕНД    знак доходности за 14/28/56 дней: топ-30, топ-80 и отдельно BTC+ETH+SOL.
КОРЗИНА  раз в неделю long 20% лучших, short 20% худших по сумме рангов: сила за 28 дней,
         низкий funding, низкая волатильность. Обновляется по 1/7 в день.
КЭРРИ    спот BTC против такого же шорта (CARRY доли счёта); добавляется отдельно.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

CARRY = 1 / 3           # номинал "спот + шорт BTC" в долях счёта
VOL_TARGET = 0.12       # годовая волатильность торговой части
MAX_GROSS = 3.0         # предел суммарного номинала фьючерсов без кэрри
HISTORY_DAYS = 300      # столько закрытых дней нужно живому боту
MAJORS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
YEAR = 365


class Market:
    """Общие таблицы и виртуальный PnL, по которому масштабируются части портфеля."""

    def __init__(self, close: pd.DataFrame, turnover: pd.DataFrame, funding: pd.DataFrame) -> None:
        self.C, self.F = close, funding.reindex_like(close).fillna(0)
        self.R = close.pct_change(fill_method=None)
        self.net = (self.R - self.F).fillna(0)
        adv = turnover.rolling(30, min_periods=20).mean()
        self.rank = adv.where(close.notna()).rank(axis=1, ascending=False)
        self.old = close.notna().cumsum() > 60
        self.vol = self.R.rolling(30, min_periods=20).std()

    def pnl(self, w: pd.DataFrame, cost: float) -> pd.Series:
        held = w.shift().fillna(0)
        return ((held * self.net[w.columns]).sum(axis=1)
                - w.diff().abs().sum(axis=1).shift().fillna(0) * cost)

    def scaled(self, w: pd.DataFrame, target: float, cap: float = 3.0, cost: float = 0.001) -> pd.DataFrame:
        """Приводит часть портфеля к целевой волатильности по её же последним 60 дням."""
        w = w.where(self.C[w.columns].notna(), 0).fillna(0)
        realized = self.pnl(w, cost).rolling(60, min_periods=30).std() * YEAR ** 0.5
        return w.mul((target / realized).clip(upper=cap).fillna(0), axis=0)


def _direction(close: pd.DataFrame) -> pd.DataFrame:
    return sum(np.sign(close.pct_change(n, fill_method=None)) for n in (14, 28, 56)) / 3


def _trend(m: Market, top: int) -> pd.DataFrame:
    chosen = (m.rank <= top) & m.old
    inverse = (1 / m.vol).where(chosen)
    return (_direction(m.C) * inverse).div(inverse.sum(axis=1), axis=0)


def _trend_majors(m: Market) -> pd.DataFrame:
    c = m.C.reindex(columns=list(MAJORS))
    vol = m.R.reindex(columns=c.columns).ewm(span=30, min_periods=20).std() * YEAR ** 0.5
    w = m.scaled((_direction(c) / vol / len(MAJORS)).fillna(0), 0.15, cap=5.0, cost=0.0)
    return w.mul((2 / w.abs().sum(axis=1)).clip(upper=1).fillna(0), axis=0)


def _basket(m: Market, top: int) -> pd.DataFrame:
    liquid = m.rank <= top
    ranked = lambda x: x.where(liquid).rank(axis=1, pct=True)
    score = (ranked(m.C.pct_change(28, fill_method=None)) + ranked(-m.F.rolling(7).mean()) + ranked(-m.vol))
    place = score.where(liquid & m.old).rank(axis=1, pct=True)
    raw = ((place > 0.8).astype(float) - (place <= 0.2).astype(float)) / m.vol.clip(lower=0.01)
    longs, shorts = raw.clip(lower=0), -raw.clip(upper=0)
    w = longs.div(longs.sum(axis=1), axis=0) * 0.5 - shorts.div(shorts.sum(axis=1), axis=0) * 0.5
    # Семь траншей вместо ребаланса в один день недели: результат не зависит от выбора дня.
    return w.fillna(0).rolling(7, min_periods=1).mean()


def target_weights(close: pd.DataFrame, turnover: pd.DataFrame, funding: pd.DataFrame) -> pd.DataFrame:
    """Веса фьючерсов без кэрри на конец каждого дня. Живому боту нужна последняя строка."""
    m = Market(close, turnover, funding)
    full = lambda w: w.reindex(columns=close.columns).fillna(0)
    trend = (full(m.scaled(_trend(m, 30), 0.15)) + full(m.scaled(_trend(m, 80), 0.15))) / 2
    trend = (trend + full(_trend_majors(m))) / 2
    basket = (full(m.scaled(_basket(m, 30), 0.15)) + full(m.scaled(_basket(m, 80), 0.15))) / 2
    w = m.scaled((trend + basket) / 2, VOL_TARGET)
    return w.mul((MAX_GROSS / w.abs().sum(axis=1)).clip(upper=1).fillna(0), axis=0)
