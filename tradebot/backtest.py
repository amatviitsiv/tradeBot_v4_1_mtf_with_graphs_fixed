"""Портфельный бектест: один счёт, все монеты, комиссии, проскальзывание, funding.

    python -m tradebot.backtest --start 2022-01-01 --end 2025-01-01
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from tradebot.data_loader import load
from tradebot.features import HOUR_MS, to_hourly
from tradebot.risk import RiskLimits, size_position
from tradebot.simulator import SLIPPAGE, TAKER, outcomes
from tradebot.strategy import EXIT, SYMBOLS, prepare

DAY_MS = 86_400_000


def candidates(symbol: str) -> tuple[pd.DataFrame, pd.Series]:
    """Все сигналы монеты с независимо посчитанным исходом + часовые закрытия."""
    m5, funding = load(f"{symbol}_5m"), load(f"{symbol}_funding")
    h1 = to_hourly(m5)
    btc = h1 if symbol == "BTCUSDT" else to_hourly(load("BTCUSDT_5m"))
    f = prepare(h1, funding, btc)
    s = f[f["side"] != 0]
    trades = outcomes(m5, funding, s["open_time"].to_numpy() + HOUR_MS, s["side"].to_numpy(),
                      s["atr"].to_numpy(), EXIT)
    trades["symbol"], trades["regime"], trades["rule"] = symbol, s["regime"].values, s["rule"].values
    # Сила сигнала нужна только чтобы выбрать, кого взять при нехватке слотов.
    trades["score"] = s["vol_z"].to_numpy()
    closes = pd.Series(f["close"].to_numpy(), index=f["open_time"].to_numpy() + HOUR_MS)
    return trades[trades["net"].notna()], closes


def simulate(trades: pd.DataFrame, closes: dict[str, pd.Series], limits: RiskLimits,
             start: int, end: int, equity0: float = 10_000.0) -> tuple[pd.DataFrame, pd.Series]:
    """Идёт по времени: закрывает, проверяет лимиты, открывает. Equity с учётом открытых."""
    cand = trades[(trades["entry_ms"] >= start) & (trades["entry_ms"] < end)]
    cand = cand.sort_values(["entry_ms", "score"], ascending=[True, False])
    cash, opened, done = equity0, [], []
    for t in cand.itertuples(index=False):
        for p in [p for p in opened if p["exit_ms"] <= t.entry_ms]:
            cash += p["pnl"]
            opened.remove(p)
        qty_notional = size_position(cash, t.entry, t.atr * EXIT.sl, t.side, t.symbol,
                                     [(p["symbol"], p["side"], p["notional"]) for p in opened], limits)
        if qty_notional <= 0:
            continue
        row = t._asdict() | {"notional": qty_notional, "pnl": qty_notional * t.net}
        opened.append(row)
        done.append(row)
    result = pd.DataFrame(done)
    grid = np.arange(start, end + 1, HOUR_MS)
    curve = np.full(len(grid), equity0)
    for p in done:
        a, b = np.searchsorted(grid, [p["entry_ms"], p["exit_ms"]])
        curve[b:] += p["pnl"]
        px = closes[p["symbol"]].reindex(grid[a:b]).ffill().to_numpy()
        mark = p["notional"] * (p["side"] * (px / p["entry"] - 1) - TAKER - SLIPPAGE)
        curve[a:b] += np.nan_to_num(mark)
    return result, pd.Series(curve, index=pd.to_datetime(grid, unit="ms"))


def summary(t: pd.DataFrame) -> dict[str, float]:
    """breakeven: винрейт, при котором эти же средние прибыль и убыток дают ноль."""
    win, loss = t.loc[t["net"] > 0, "net"], t.loc[t["net"] <= 0, "net"]
    avg_loss = -loss.mean() if len(loss) else 0.0
    weekly = t.groupby(t["entry_ms"] // (7 * DAY_MS))["net"].sum()
    return {"n": len(t), "win%": 100 * len(win) / len(t),
            "breakeven%": 100 * avg_loss / (win.mean() + avg_loss) if len(win) else np.nan,
            "avg_bps": 1e4 * t["net"].mean(), "PF": win.sum() / -loss.sum() if len(loss) else np.inf,
            "t": weekly.mean() / weekly.std() * np.sqrt(len(weekly)) if len(weekly) > 2 else np.nan}


def report(trades: pd.DataFrame, curve: pd.Series) -> None:
    show = lambda key: print(pd.DataFrame({k: summary(g) for k, g in trades.groupby(key)}).T
                             .round(2).to_string(), "\n")
    print(pd.DataFrame({"TOTAL": summary(trades)}).T.round(2).to_string(), "\n")
    show("regime"), show(["regime", "rule", "side"]), show("symbol")
    show(pd.to_datetime(trades["entry_ms"], unit="ms").dt.year.rename("year"))
    daily = curve.resample("1D").last().pct_change().dropna()
    idle = np.diff(np.sort(trades["entry_ms"].to_numpy())) / DAY_MS
    years = len(daily) / 365
    print(f"доходность {100 * (curve.iloc[-1] / curve.iloc[0] - 1):.1f}%  "
          f"годовых {100 * ((curve.iloc[-1] / curve.iloc[0]) ** (1 / years) - 1):.1f}%  "
          f"макс.просадка {100 * (1 - curve / curve.cummax()).max():.1f}%  "
          f"Sharpe {daily.mean() / daily.std() * np.sqrt(365):.2f}")
    print(f"сделок в неделю {len(trades) / len(daily) * 7:.1f}  "
          f"самый долгий простой {idle.max():.1f} дн.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--symbols", nargs="+", default=list(SYMBOLS))
    parser.add_argument("--start", default="2022-01-01")
    parser.add_argument("--end", default="2025-01-01", help="не включая")
    parser.add_argument("--risk", type=float, default=RiskLimits.risk_per_trade)
    parser.add_argument("--out", help="CSV для списка сделок")
    args = parser.parse_args()
    ms = lambda text: int(pd.Timestamp(text).value // 10**6)
    with ProcessPoolExecutor(min(5, len(args.symbols))) as pool:
        parts = list(pool.map(candidates, args.symbols))
    closes = {s: c for s, (_, c) in zip(args.symbols, parts)}
    trades, curve = simulate(pd.concat([t for t, _ in parts]), closes,
                             RiskLimits(risk_per_trade=args.risk), ms(args.start), ms(args.end))
    report(trades, curve)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        trades.assign(entry_time=pd.to_datetime(trades["entry_ms"], unit="ms")).to_csv(args.out, index=False)


if __name__ == "__main__":
    main()
