"""Портфель из групп схем: внутри группы среднее по ВСЕМ вариантам, между группами равный риск."""
import itertools
import numpy as np, pandas as pd
import research.universe as U
from research.alternatives import B3, pnl as pnl3, target, trend
from tradebot.carry import CarryConfig, intervals, simulate
END = "2026-11-30"

def groups(cost):
    P = {k: U.scale(U.run(w, cost)) for k, w in W.items()}; m = lambda s: sum(v for k, v in P.items() if s in k) / sum(s in k for k in P)
    t3 = pnl3(target(trend(B3)), cost * .7).reindex(U.C.index).fillna(0)
    return pd.DataFrame({"тренд": (m("тренд каждой") + t3) / 2, "листинги": m("новых листингов"), "альты/BTC": m("шорт альтов"), "корзина сильные/слабые": m("смесь")})

def full(r):
    r = r["2022":END]; e = (1 + r).cumprod(); u = e < e.cummax(); g = (~u).cumsum()[u]; mo = r.resample("ME").sum()
    return U.stats(r) | {"дней без максимума": g.value_counts().max(), "месяцев+%": 100 * (mo > 0).mean(), "худший мес.%": 100 * mo.min()}

if __name__ == "__main__":
    pd.set_option("display.width", 230); W = U.schemes(); G = groups(.0010)
    c, _ = simulate(intervals("BTCUSDT", "2022-01-01", "2026-12-25"), CarryConfig()); carry = c.resample("D").last().pct_change().reindex(G.index).fillna(0)
    print("Группы"); print(pd.DataFrame({k: full(G[k]) for k in G}).T.round(2).to_string()); print(G["2022":END].corr().round(2).to_string())
    def port(names, g=G, vol=.12): return U.scale(sum(g[n] for n in names) / len(names), vol)
    N = list(G); rows = {}
    for n in range(2, 5):
        for q in itertools.combinations(N, n): rows[" + ".join(q)] = full(port(q))
    print("\nВсе портфели, волатильность 12%"); print(pd.DataFrame(rows).T.round(2).to_string())
    A = port(N); T = ("тренд", "листинги"); B = port(T); G2 = groups(.0020)
    lag = {k: w.shift() for k, w in W.items()}; W0 = W; W = lag; GL = groups(.0010); W = W0
    R = {"тренд+листинги": B, "то же + 50% капитала в funding BTC": B + .5 * carry, "издержки x2": port(T, G2), "вход на день позже": port(T, GL), "все 4, издержки x2": port(N, G2)}
    print("\nПрочность"); print(pd.DataFrame({k: full(v) for k, v in R.items()}).T.round(2).to_string())
    L = [k for k in W if "листингов 7-60" in k][0]; w = W[L]; print("\nлистинги 7-60: монет в шорте в среднем", (w < 0).sum(axis=1)["2022":].groupby(w["2022":].index.year).mean().round(1).to_dict(), "номинал шорта", (-w.clip(upper=0)).drop(columns="BTCUSDT").sum(axis=1)["2022":].mean().round(2))
    h = w.shift().fillna(0); alt = (h * U.NET).drop(columns="BTCUSDT").sum(axis=1); f = -(h * U.F).drop(columns="BTCUSDT").sum(axis=1)
    Y = lambda x: (100 * x["2022":].groupby(x["2022":].index.year).sum()).round(1).to_dict(); print("нога шорта", Y(alt), "\nнога BTC", Y((h * U.NET)["BTCUSDT"]), "\nfunding шорта", Y(f), "\nхудший день", U.scale(U.run(w))["2022":].min().round(3))
