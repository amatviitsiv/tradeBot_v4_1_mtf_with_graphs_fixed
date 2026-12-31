"""Стресс-тесты замороженной стратегии на 2022-2025: не держится ли результат на случайности."""
import sys
from concurrent.futures import ProcessPoolExecutor
import numpy as np, pandas as pd
from tradebot.backtest import simulate, summary
from tradebot.data_loader import load
from tradebot.features import HOUR_MS, to_hourly
from tradebot.risk import RiskLimits
from tradebot.simulator import Exit, outcomes
from tradebot.strategy import EXIT, SYMBOLS, prepare

A, B = (pd.Timestamp(x).value // 10**6 for x in ("2022-01-01", "2026-01-01"))
EXITS = {"tp1.5/sl3/48h": Exit(1.5, 3, 48), "tp2/sl3/48h": Exit(2, 3, 48), "tp2.5/sl4/48h": Exit(2.5, 4, 48),
         "tp2/sl5/48h": Exit(2, 5, 48), "tp2/sl4/24h": Exit(2, 4, 24), "tp2/sl4/72h": Exit(2, 4, 72),
         "tp3/sl3/72h": Exit(3, 3, 72)}

def job(sym):
    m5, fu = load(f"{sym}_5m"), load(f"{sym}_funding"); h1 = to_hourly(m5)
    f = prepare(h1, fu, to_hourly(load("BTCUSDT_5m")))
    f = f[(f.open_time >= A) & (f.open_time < B)]; s = f[f.side != 0]
    def run(q, side, ex=EXIT, delay=0):
        t = outcomes(m5, fu, q.open_time.to_numpy() + HOUR_MS + delay, side, q.atr.to_numpy(), ex)
        t["symbol"], t["regime"], t["score"] = sym, q.regime.values, q.vol_z.values
        return t[t.net.notna()]
    out = {"база": run(s, s.side.to_numpy()), "вход на 5 мин позже": run(s, s.side.to_numpy(), delay=300_000),
           "вход на 1 час позже": run(s, s.side.to_numpy(), delay=HOUR_MS)}
    x = out["база"].copy(); x["net"] -= .001; out["издержки +10 б.п. на сделку"] = x
    for k, ex in EXITS.items(): out[k] = run(s, s.side.to_numpy(), ex)
    rng = np.random.default_rng(abs(hash(sym[:3])) % 1000 if False else sum(map(ord, sym)))
    for i in range(5):
        q = pd.concat([g.iloc[np.sort(rng.choice(len(g), (s.regime == r).sum(), replace=False))]
                       for r, g in f.groupby("regime")]).sort_values("open_time")
        out[f"случайный вход {i+1}"] = run(q, rng.choice([-1, 1], len(q)))
    return out, pd.Series(f.close.to_numpy(), index=f.open_time.to_numpy() + HOUR_MS)

if __name__ == "__main__":
    with ProcessPoolExecutor(5) as p: parts = list(p.map(job, SYMBOLS))
    closes = {s: c for s, (_, c) in zip(SYMBOLS, parts)}; rows = {}
    for k in parts[0][0]:
        t, c = simulate(pd.concat([o[k] for o, _ in parts]), closes, RiskLimits(), A, B)
        rows[k] = summary(t) | {"итог%": 100 * (c.iloc[-1] / c.iloc[0] - 1), "просадка%": 100 * (1 - c / c.cummax()).max()}
        if k == "база":
            for name, sub in {"только BTC+ETH": SYMBOLS[:2], "BTC+ETH+SOL": SYMBOLS[:3]}.items():
                t, c = simulate(pd.concat([o[k] for s, (o, _) in zip(SYMBOLS, parts) if s in sub]), closes, RiskLimits(), A, B)
                rows[name] = summary(t) | {"итог%": 100 * (c.iloc[-1] / c.iloc[0] - 1), "просадка%": 100 * (1 - c / c.cummax()).max()}
    print(pd.DataFrame(rows).T.round(2).to_string())
