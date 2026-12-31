"""Бектест заработка на funding: куплен спот, на то же количество монет открыт шорт фьючерса.

Решения принимаются раз в 8 часов, сразу после начисления funding, по уже известным ставкам.
Ликвидация проверяется по 5m максимумам фьючерса. Свободные деньги дохода не приносят.

    python -m tradebot.carry
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from tradebot.data_loader import load
from tradebot.simulator import BAR_MS

YEAR = 3 * 365      # начислений funding в год


@dataclass(frozen=True)
class CarryConfig:
    margin: float = 0.5             # залог шорта / номинал при открытии (0.5 = плечо 2)
    low: float = 0.25               # ниже: переносим деньги в залог (продаём часть обеих ног)
    high: float = 0.90              # выше: возвращаем лишний залог в позицию
    maintenance: float = 0.01       # уровень ликвидации
    enter: float | None = None      # средняя ставка за lookback, годовых; None = всегда в позиции
    leave: float = 0.0
    lookback: int = 21              # начислений (7 дней)
    spot_cost: float = 0.0012       # комиссия 0.1% + проскальзывание 0.02%
    perp_cost: float = 0.0007       # комиссия 0.05% + проскальзывание 0.02%


def intervals(symbol: str, start: str, end: str) -> pd.DataFrame:
    """Строка = начисление: цены сразу после него и максимум фьючерса до следующего."""
    perp = load(f"{symbol}_5m").set_index("open_time")
    spot = load(f"{symbol}_spot").set_index("open_time")["open"].reindex(perp.index).ffill()
    f = load(f"{symbol}_funding")
    f["bar"] = f["time"] // BAR_MS * BAR_MS
    lo, hi = (pd.Timestamp(x).value // 10**6 for x in (start, end))
    # Прогрев среднего считаем до отсечения периода.
    f["mean21"] = f["rate"].rolling(21).mean()
    f = f[(f["bar"] >= lo) & (f["bar"] < hi) & f["bar"].isin(perp.index)].reset_index(drop=True)
    pos = perp.index.get_indexer(f["bar"])
    f["spot"], f["perp"] = spot.to_numpy()[pos], perp["open"].to_numpy()[pos]
    high = perp["high"].to_numpy()
    f["peak"] = [high[a:b].max() for a, b in zip(pos, [*pos[1:], pos[-1] + 1])]
    return f


def simulate(f: pd.DataFrame, cfg: CarryConfig) -> tuple[pd.Series, dict[str, float]]:
    mean = f["mean21"] if cfg.lookback == 21 else f["rate"].rolling(cfg.lookback).mean()
    mean = mean.to_numpy() * YEAR
    cash, qty, wallet, last = 1.0, 0.0, 0.0, 0.0    # wallet: залог с уже учтённым PnL шорта
    curve = np.empty(len(f))
    out = {"funding": 0.0, "costs": 0.0, "opens": 0, "rebalances": 0, "liquidations": 0, "bars_in": 0}
    fee = cfg.spot_cost + cfg.perp_cost

    def build(equity: float, spot: float, perp: float) -> tuple[float, float]:
        q = equity / (spot + cfg.margin * perp)
        return q, equity - q * spot

    for i, (rate, spot, perp, peak) in enumerate(f[["rate", "spot", "perp", "peak"]].to_numpy()):
        if qty:
            wallet += qty * (last - perp)
            paid = rate * qty * perp
            wallet += paid
            out["funding"] += paid
            out["bars_in"] += 1
        equity = cash + qty * spot + wallet
        want = cfg.enter is None or (mean[i] > (cfg.leave if qty else cfg.enter))
        if qty and (not want or i == len(f) - 1):
            cost = qty * (spot * cfg.spot_cost + perp * cfg.perp_cost)
            cash, qty, wallet, equity = equity - cost, 0.0, 0.0, equity - cost
            out["costs"] += cost
        elif not qty and want and i < len(f) - 1:
            q, _ = build(equity, spot, perp)
            cost = q * spot * fee
            qty, wallet = build(equity - cost, spot, perp)
            cash, equity = 0.0, equity - cost
            out["costs"] += cost
            out["opens"] += 1
        elif qty and not cfg.low <= wallet / (qty * perp) <= cfg.high:
            q, _ = build(equity, spot, perp)
            cost = abs(q - qty) * spot * fee
            qty, wallet = build(equity - cost, spot, perp)
            equity -= cost
            out["costs"] += cost
            out["rebalances"] += 1
        if qty and wallet + qty * (perp - peak) < cfg.maintenance * qty * peak:
            # Залог потерян, спот остался; продаём его и выходим в деньги.
            cash, qty, wallet = qty * peak * (spot / perp) * (1 - cfg.spot_cost), 0.0, 0.0
            equity = cash
            out["liquidations"] += 1
        last = perp
        curve[i] = equity
    return pd.Series(curve, index=pd.to_datetime(f["time"], unit="ms")), out


def stats(curve: pd.Series, out: dict[str, float]) -> dict[str, float]:
    years = (curve.index[-1] - curve.index[0]).days / 365
    month = curve.resample("30D").last().pct_change().dropna()
    return {"годовых%": 100 * (curve.iloc[-1] ** (1 / years) - 1),
            "просадка%": 100 * (1 - curve / curve.cummax().clip(lower=1)).max(),
            "месяцев в плюсе%": 100 * (month > 0).mean(), "в позиции%": 100 * out["bars_in"] / len(curve),
            "funding%": 100 * out["funding"], "издержки%": 100 * out["costs"], "входов": out["opens"],
            "ребаланс": out["rebalances"], "ликвидаций": out["liquidations"]}


VARIANTS = {
    "всегда, залог 50%": CarryConfig(),
    "всегда, залог 100%": CarryConfig(margin=1.0, low=0.5, high=1.8),
    "всегда, залог 33%": CarryConfig(margin=0.33, low=0.15, high=0.6),
    "вход >5%, выход <0": CarryConfig(enter=0.05),
    "вход >8%, выход <2%": CarryConfig(enter=0.08, leave=0.02),
    "вход >10%, выход <5%": CarryConfig(enter=0.10, leave=0.05),
}


def main() -> None:
    pd.set_option("display.width", 220)
    data = {(s, p): intervals(s, *p) for s in ("BTCUSDT", "ETHUSDT")
            for p in (("2022-01-01", "2025-01-01"), ("2025-01-01", "2026-12-25"))}
    for (symbol, period), f in data.items():
        print(f"\n{symbol} {period[0]} .. {period[1]}")
        print(pd.DataFrame({k: stats(*simulate(f, c)) for k, c in VARIANTS.items()}).T.round(2).to_string())
    print("\nПо годам, залог 50%: доход %, максимальная просадка %")
    rows = {}
    for symbol in ("BTCUSDT", "ETHUSDT"):
        for name in ("всегда, залог 50%", "вход >5%, выход <0"):
            curve, _ = simulate(intervals(symbol, "2022-01-01", "2026-12-25"), VARIANTS[name])
            year = curve.groupby(curve.index.year).last()
            rows[symbol, name] = (100 * (year / year.shift(fill_value=1.0) - 1)).round(2)
    print(pd.DataFrame(rows).T.to_string())
    print("\nИздержки x2, 2022-2026, залог 50%; и запас до ликвидации")
    for symbol in ("BTCUSDT", "ETHUSDT"):
        f = intervals(symbol, "2022-01-01", "2026-12-25")
        double = stats(*simulate(f, replace(CarryConfig(), spot_cost=.0024, perp_cost=.0014)))
        jump = (f["peak"] / f["perp"] - 1).max()
        print(f"{symbol}: {double['годовых%']:.2f}% годовых; худший рост за 8 часов в истории {jump:.1%}")
    for name in ("всегда, залог 100%", "всегда, залог 50%", "всегда, залог 33%"):
        c = VARIANTS[name]
        print(f"{name}: в худший момент выдержит рост на {(1 + c.low) / (1 + c.maintenance) - 1:.1%} за 8 часов")


if __name__ == "__main__":
    main()
