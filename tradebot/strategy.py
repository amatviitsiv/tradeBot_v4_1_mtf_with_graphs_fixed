"""Торговые правила по режимам рынка. Параметры подобраны только на 2022-2024.

FLOW_BREAKOUT  (TREND_UP, TREND_DOWN): закрытие за 48-часовым экстремумом на
               двойном объёме и с аномальным перевесом рыночных ордеров в ту же сторону.
FUNDING_LONG   (TREND_DOWN): толпа платит за шорт (funding < 0), цена у нижней границы
               трёх суток: покупка против перегруженных шортов.
VOL_PULLBACK   (HIGH_VOL): резкий откат против недельного тренда BTC: вход по тренду BTC.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from tradebot.features import HOUR_MS, add_features
from tradebot.regime import DOWN, RANGE, SHOCK, UP, classify
from tradebot.simulator import Exit

SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
# В боковике (RANGE) преимущество почти нулевое, поэтому новых входов там нет.
TRADED_REGIMES = (UP, DOWN, SHOCK)
EXIT = Exit(tp=2.0, sl=4.0, hours=48)
MIN_HISTORY = 30 * 24 + 24      # часов: месячная база для объёма, потока и волатильности


def prepare(h1: pd.DataFrame, funding: pd.DataFrame, btc_h1: pd.DataFrame) -> pd.DataFrame:
    """Признаки, режим и сигнал на закрытии каждой часовой свечи (вход на следующей)."""
    f = add_features(h1)
    f["imbz"] = (f["imb"] - f["imb"].rolling(720).mean()) / f["imb"].rolling(720).std()
    decided = f["open_time"].to_numpy() + HOUR_MS
    known = np.searchsorted(funding["time"].to_numpy(), decided, "right") - 1
    rate = funding["rate"].rolling(9).mean().to_numpy()
    f["fund"] = np.where(known >= 0, rate[np.maximum(known, 0)], np.nan)
    btc = add_features(btc_h1).set_index("open_time")["trend"]
    f["btc_trend"] = btc.reindex(f["open_time"]).to_numpy()
    f["regime"] = classify(f)
    f["side"], f["rule"] = _signals(f)
    f.loc[~f["regime"].isin(TRADED_REGIMES) | (f.index < MIN_HISTORY), ["side", "rule"]] = (0, "")
    return f


def _signals(f: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    calm = f["regime"] != SHOCK
    burst = calm & (f["vol_z"] > 2)
    rules = [
        ("FLOW_BREAKOUT", 1, burst & f["regime"].isin([UP, RANGE])
         & (f["close"] > f["hh48"]) & (f["imbz"] > 1)),
        ("FLOW_BREAKOUT", -1, burst & f["regime"].isin([DOWN, RANGE])
         & (f["close"] < f["ll48"]) & (f["imbz"] < -1)),
        ("FUNDING_LONG", 1, (f["regime"] == DOWN) & (f["fund"] < 0) & (f["z72"] < -1)),
        ("VOL_PULLBACK", 1, ~calm & (f["btc_trend"] > 0.8) & (f["z24"] < -1.5)),
        ("VOL_PULLBACK", -1, ~calm & (f["btc_trend"] < -0.8) & (f["z24"] > 1.5)),
    ]
    side, name = np.zeros(len(f), int), np.full(len(f), "", dtype="U16")
    for rule, direction, mask in rules:
        hit = mask.to_numpy() & (side == 0)
        side[hit], name[hit] = direction, rule
    return side, name
