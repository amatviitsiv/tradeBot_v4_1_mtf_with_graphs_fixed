"""Причинные признаки на закрытых часовых свечах. Общий код для бектеста и живого бота."""
from __future__ import annotations

import numpy as np
import pandas as pd

HOUR_MS = 3_600_000


def to_hourly(m5: pd.DataFrame) -> pd.DataFrame:
    """5m -> 1h; остаются только часы, в которых есть все 12 свечей."""
    hour = m5["open_time"] // HOUR_MS * HOUR_MS
    out = m5.groupby(hour, sort=True).agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
        volume=("volume", "sum"), taker_base=("taker_base", "sum"), n=("close", "size"))
    return out[out["n"] == 12].drop(columns="n").rename_axis("open_time").reset_index()


def rsi(close: pd.Series, n: int) -> pd.Series:
    diff = close.diff()
    up = diff.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    down = (-diff.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / down.replace(0, np.nan))


def add_features(h1: pd.DataFrame) -> pd.DataFrame:
    df = h1.copy()
    close, high, low = df["close"], df["high"], df["low"]
    prev = close.shift()
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    df["atr"] = tr.rolling(24).mean()
    df["atr_pct"] = df["atr"] / close
    df["vol_ratio"] = df["atr"] / tr.rolling(24 * 30).mean()
    df["ema50"] = close.ewm(span=50, adjust=False).mean()
    df["ema200"] = close.ewm(span=200, adjust=False).mean()
    # Наклон недели в единицах её же шума: знак задаёт сторону, модуль - силу тренда.
    logret = np.log(close).diff()
    df["trend"] = logret.rolling(168).sum() / (logret.rolling(168).std() * np.sqrt(168))
    df["ret24"] = close.pct_change(24)
    for n in (24, 72):
        mean, std = close.rolling(n).mean(), close.rolling(n).std()
        df[f"z{n}"] = (close - mean) / std
    df["rsi2"], df["rsi14"] = rsi(close, 2), rsi(close, 14)
    df["hh48"], df["ll48"] = high.rolling(48).max().shift(), low.rolling(48).min().shift()
    df["vol_z"] = df["volume"] / df["volume"].rolling(168).mean()
    df["imb"] = 2 * df["taker_base"].rolling(6).sum() / df["volume"].rolling(6).sum() - 1
    df["move"] = (close - df["open"]) / df["atr"]
    df["hour"] = (df["open_time"] // HOUR_MS) % 24
    return df
