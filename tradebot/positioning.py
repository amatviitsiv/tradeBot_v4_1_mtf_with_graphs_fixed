"""Признаки из открытого интереса, лонг/шорт, премии и спота. Окно не длиннее 14 дней:
живой API Binance отдаёт эти ряды только за последние 30 дней."""
from __future__ import annotations

import numpy as np
import pandas as pd

from tradebot.features import HOUR_MS, to_hourly

LAG_MS = 600_000    # считаем, что метрики доступны с опозданием 10 минут
WINDOW = 14 * 24


def zscore(x: pd.Series, n: int = WINDOW) -> pd.Series:
    return (x - x.rolling(n, min_periods=n // 2).mean()) / x.rolling(n, min_periods=n // 2).std()


def asof(times: np.ndarray, values: np.ndarray, at: np.ndarray, max_age: int = 2 * HOUR_MS) -> np.ndarray:
    k = np.searchsorted(times, at, "right") - 1
    fresh = (k >= 0) & (at - times[np.maximum(k, 0)] <= max_age)
    return np.where(fresh, values[np.maximum(k, 0)], np.nan)


def add_positioning(f: pd.DataFrame, metrics: pd.DataFrame, spot5: pd.DataFrame, prem5: pd.DataFrame) -> pd.DataFrame:
    f = f.copy()
    decided = f["open_time"].to_numpy() + HOUR_MS
    mt = metrics["time"].to_numpy()
    for c in ("oi", "top_acc", "top_pos", "crowd"):
        v = metrics[c].where(metrics[c] > 0).to_numpy()
        f[c] = np.log(asof(mt, v, decided - LAG_MS))
    spot = to_hourly(spot5).set_index("open_time").reindex(f["open_time"])
    prem = prem5["close"].rolling(12).mean().to_numpy()
    f["prem"] = asof(prem5["open_time"].to_numpy() + 300_000, prem, decided)
    ret = np.log(f["close"])
    f["oi4"], f["oi24"] = zscore(f["oi"].diff(4)), zscore(f["oi"].diff(24))
    f["crowd_z"], f["top_z"], f["acc_z"] = (zscore(f[c]) for c in ("crowd", "top_pos", "top_acc"))
    f["crowd_d"], f["top_d"] = zscore(f["crowd"].diff(4)), zscore(f["top_pos"].diff(4))
    f["smart"] = zscore(f["top_pos"] - f["crowd"])
    f["prem_z"] = zscore(f["prem"])
    sv, sb = spot["volume"].to_numpy(), spot["taker_base"].to_numpy()
    roll = lambda x, n: pd.Series(x, index=f.index).rolling(n).sum()
    for n in (4, 24):
        s_imb = 2 * roll(sb, n) / roll(sv, n) - 1
        p_imb = 2 * roll(f["taker_base"].to_numpy(), n) / roll(f["volume"].to_numpy(), n) - 1
        f[f"spot{n}"], f[f"perp{n}"], f[f"flow_gap{n}"] = zscore(s_imb), zscore(p_imb), zscore(s_imb - p_imb)
    f["spot_share"] = zscore(np.log(roll(sv, 6) / roll(f["volume"].to_numpy(), 6)))
    f["r4"], f["r24z"] = zscore(ret.diff(4)), zscore(ret.diff(24))
    return f
