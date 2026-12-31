"""Тот же портфель без единого изменения на 2020-06..2021-12, которых не видела ни одна проверка."""
import os
os.environ["WITH_2020"] = "1"
import numpy as np, pandas as pd
import research.universe as U
D = 365

def trend3(fee=.0007, lag=0):
    c = U.C[["BTCUSDT", "ETHUSDT", "SOLUSDT"]]; r, f = c.pct_change(fill_method=None), U.F[c.columns]
    vol = r.ewm(span=30, min_periods=20).std() * D ** .5
    raw = (sum(np.sign(c.pct_change(n, fill_method=None)) for n in (14, 28, 56)) / 3 / vol / 3).shift(lag).fillna(0)
    def pnl(w, cost):
        h = w.shift().fillna(0); return (h * (r - f).fillna(0)).sum(axis=1) - w.diff().abs().sum(axis=1).shift().fillna(0) * cost
    s = (.15 / (pnl(raw, 0).rolling(60, min_periods=30).std() * D ** .5)).clip(upper=5); w = raw.mul(s, axis=0).fillna(0)
    return pnl(w.mul((2 / w.abs().sum(axis=1)).clip(upper=1), axis=0).fillna(0), fee)

def st(r):
    e = (1 + r).cumprod(); return {"итог%": 100 * (e.iloc[-1] - 1), "Sharpe": r.mean() / r.std() * D ** .5, "просадка%": 100 * (1 - e / e.cummax().clip(lower=1)).max()}

if __name__ == "__main__":
    pd.set_option("display.width", 200); P = {k: U.scale(U.run(w)) for k, w in U.schemes().items()}
    m = lambda s: sum(v for k, v in P.items() if s in k) / sum(s in k for k in P); t3 = trend3()
    G = pd.DataFrame({"тренд": (m("тренд каждой") + t3) / 2, "листинги": m("новых листингов"), "альты/BTC": m("шорт альтов"), "корзина": m("смесь")})
    G["тренд BTC+ETH+SOL"] = t3; G["ПОРТФЕЛЬ"] = U.scale(G.iloc[:, :4].mean(axis=1), .12)
    print("активных монет:", U.C.notna().sum(axis=1)[["2020-06-01", "2020-12-01", "2021-06-01", "2021-12-01"]].to_dict())
    for a, b in (("2020-06-01", "2020-12-31"), ("2021-01-01", "2021-12-31"), ("2020-06-01", "2021-12-31"), ("2022-01-01", "2026-11-30")):
        print(a, b); print(pd.DataFrame({k: st(G[k][a:b]) for k in G}).T.round(2).to_string())
