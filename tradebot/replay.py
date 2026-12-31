"""Прогон бота по истории день за днём тем же счётом и тем же планировщиком, что и в paper.

    python -m research.universe_data k|f|k0|f0|s     # один раз скачать данные
    python -m tradebot.replay --equity 10000
"""
from __future__ import annotations

import argparse
import json
import urllib.request

import numpy as np
import pandas as pd

from tradebot.account import BTC, STOP, Account, Rules
from tradebot.portfolio import CARRY, HISTORY_DAYS, target_weights
from tradebot.universe import excluded, rules_from

BAND, MAX_DRAWDOWN = 0.0025, 0.15


def history() -> dict[str, pd.DataFrame]:
    read = lambda n: pd.read_pickle(f"data/universe/{n}.pkl")
    k = pd.concat([read("k0"), read("k")], ignore_index=True)
    f = pd.concat([read("f0"), read("f")], ignore_index=True)
    info = json.load(urllib.request.urlopen("https://fapi.binance.com/fapi/v1/exchangeInfo", timeout=30))
    k = k[~k["sym"].isin(excluded(info)) & (k["volume"] > 0)]
    k = k.assign(day=pd.to_datetime(k["open_time"], unit="ms"))
    out = {c: k.pivot_table(index="day", columns="sym", values=c) for c in ("close", "quote_volume", "high", "low")}
    f = f[f["sym"].isin(out["close"].columns)]
    day = pd.to_datetime(f["time"] - 1, unit="ms").dt.floor("D")
    out["funding"] = (f.assign(day=day).pivot_table(index="day", columns="sym", values="rate", aggfunc="sum")
                      .reindex_like(out["close"]).fillna(0))
    s = read("s")
    s = s[s["sym"] == BTC]
    t = s["open_time"].astype("int64")
    spot = pd.Series(s["close"].to_numpy(float), pd.to_datetime(t.where(t < 10**14, t // 1000), unit="ms"))
    out["spot"] = spot.reindex(out["close"].index).fillna(out["close"][BTC]).to_frame("spot")
    out["rules"] = rules_from(info)
    return out


def replay(h: dict, weights: pd.DataFrame, equity0: float, start: str, end: str, *, band: float = BAND,
           carry: float = CARRY, stops: bool = True, delay: int = 0,
           max_drawdown: float = MAX_DRAWDOWN) -> tuple[pd.Series, dict]:
    days = h["close"].loc[start:end].index
    w = weights.shift(delay)
    close, high, low, fund = (h[c].to_numpy() for c in ("close", "high", "low", "funding"))
    cols = list(h["close"].columns)
    where = {s: j for j, s in enumerate(cols)}
    acc, curve, orders, stopped, gross, peak, halted = Account(equity0), [], 0, 0, [], equity0, None
    for day in days:
        i = h["close"].index.get_loc(day)
        spot = float(h["spot"]["spot"].iloc[i])
        prices = {s: close[i, j] for s, j in where.items() if close[i, j] == close[i, j]}
        for s in list(acc.qty):
            j = where[s]
            if s not in prices:             # монету сняли с торгов: выход по последней цене
                acc.trade(s, -acc.qty[s], acc.ref[s])
                continue
            acc.pay_funding(s, fund[i, j], prices[s])
            # Шорт кэрри закрыт спотом, поэтому BTC аварийным стопом не закрываем.
            stop = acc.stop_price(s)
            if stops and s != BTC and (low[i, j] <= stop if acc.qty[s] > 0 else high[i, j] >= stop):
                acc.trade(s, -acc.qty[s], stop * (0.99 if acc.qty[s] > 0 else 1.01))
                stopped += 1
        equity = acc.equity(prices, spot)
        peak = max(peak, equity)
        if halted is None and equity < peak * (1 - max_drawdown):
            acc.flatten(prices, spot)
            halted = day
        if halted is None:
            row = w.iloc[i]
            row = row[row != 0].dropna()
            row = row[row.index.isin(prices)]
            orders += len(acc.rebalance(row.to_dict(), carry, prices, spot, h["rules"], band))
            gross.append(sum(abs(q) * prices[s] for s, q in acc.qty.items()) / equity)
        curve.append(acc.equity(prices, spot))
    return pd.Series(curve, days), {"ордеров/день": orders / len(days), "стопов": stopped,
                                    "позиций": len(acc.qty), "плечо ср.": np.mean(gross),
                                    "плечо макс.": np.max(gross), "издержки%/год": 100 * acc.costs / np.mean(curve) / len(days) * 365,
                                    "остановлен": "" if halted is None else str(halted.date())}


def stats(curve: pd.Series, equity0: float) -> dict[str, float]:
    r = curve.pct_change().fillna(curve.iloc[0] / equity0 - 1)
    under = curve < curve.cummax()
    longest = (~under).cumsum()[under].value_counts().max()
    return {"год.%": 100 * ((curve.iloc[-1] / equity0) ** (365 / len(curve)) - 1),
            "просадка%": 100 * (1 - curve / curve.cummax().clip(lower=equity0)).max(),
            "Sharpe": r.mean() / r.std() * 365 ** 0.5, "без макс., дн.": longest} | {
            str(y): 100 * ((1 + x).prod() - 1) for y, x in r.groupby(r.index.year)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--equity", type=float, default=10_000)
    parser.add_argument("--start", default="2020-06-01")
    parser.add_argument("--end", default="2026-11-30")
    parser.add_argument("--full", action="store_true", help="ещё капитал, издержки, задержка, сверка окна")
    args = parser.parse_args()
    pd.set_option("display.width", 240)
    h = history()
    weights = target_weights(h["close"], h["quote_volume"], h["funding"])
    runs = {f"счёт {args.equity:g}": (args.equity, {})}
    if args.full:
        runs |= {f"счёт {e:g}": (e, {}) for e in (300, 1000, 3000, 100_000)}
        runs |= {"без спота и кэрри": (args.equity, {"carry": 0.0}), "без стопов": (args.equity, {"stops": False}),
                 "полоса 0": (args.equity, {"band": 0.0}), "полоса 1%": (args.equity, {"band": 0.01}),
                 "на день позже": (args.equity, {"delay": 1})}
    rows = {}
    for name, (equity, options) in runs.items():
        curve, extra = replay(h, weights, equity, args.start, args.end, **options)
        rows[name] = {k: round(float(v), 1) for k, v in stats(curve, equity).items()} | {
            k: v if isinstance(v, str) else round(float(v), 2) for k, v in extra.items()}
    print(pd.DataFrame(rows).T.to_string())
    if args.full:
        worst, rng = 0.0, np.random.default_rng(0)
        for i in rng.integers(HISTORY_DAYS + 5, len(weights), 40):
            part = slice(i - HISTORY_DAYS + 1, i + 1)
            live = target_weights(*(h[c].iloc[part].dropna(axis=1, how="all") if c == "close" else
                                    h[c].iloc[part] for c in ("close", "quote_volume", "funding"))).iloc[-1]
            worst = max(worst, float((live.reindex(weights.columns).fillna(0) - weights.iloc[i]).abs().sum()))
        print(f"Сверка: окно {HISTORY_DAYS} дн. (как в live) против полной истории, "
              f"наибольшая разница весов за 40 дней {worst:.5f} счёта; стоп {STOP:.0%}")


if __name__ == "__main__":
    main()
