"""Тип рынка по закрытым часовым свечам."""
from __future__ import annotations

import numpy as np
import pandas as pd

UP, DOWN, RANGE, SHOCK = "TREND_UP", "TREND_DOWN", "RANGE", "HIGH_VOL"
REGIMES = (UP, DOWN, RANGE, SHOCK)


def classify(f: pd.DataFrame) -> np.ndarray:
    """HIGH_VOL важнее остальных: ATR суток минимум в 1.6 раза выше месячного.
    Тренд: недельное движение больше 0.8 его шума и цена по ту же сторону EMA200."""
    up = (f["trend"] > 0.8) & (f["close"] > f["ema200"])
    down = (f["trend"] < -0.8) & (f["close"] < f["ema200"])
    return np.select([f["vol_ratio"] > 1.6, up, down], [SHOCK, UP, DOWN], RANGE)
