from __future__ import annotations

import math


def round_down(value: float, step: float) -> float:
    if step <= 0:
        return float(value)
    return math.floor(value / step) * step
