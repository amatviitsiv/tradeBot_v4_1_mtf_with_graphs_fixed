"""Составной сигнал и walk-forward на признаках позиционирования; вход рынком или лимиткой."""
import time
from concurrent.futures import ProcessPoolExecutor
import numpy as np, pandas as pd
from research.scan_positioning import SYMS, ONE, table, ms
from tradebot.data_loader import load
from tradebot.regime import REGIMES
from tradebot.simulator import Exit, no_overlap, outcomes, TAKER, SLIPPAGE, MAKER

EX = [Exit(1, 2, 24), Exit(1.5, 3, 48), Exit(2, 4, 48), Exit(1, 3, 48), Exit(2, 2, 48)]

def limit_entry(m5, t, side, close, atr, off, wait=12):
    """Лимитка на off*ATR лучше закрытия, живёт wait*5мин; исполнена, если цена прошла СКВОЗЬ неё."""
    t0 = m5.open_time.iloc[0]; p = (t - t0) // 300_000
    px = close - side * off * atr
    ok = p + wait < len(m5); idx = np.minimum(p[:, None] + np.arange(wait), len(m5) - 1)
    lo, hi = m5.low.to_numpy()[idx], m5.high.to_numpy()[idx]
    hit = np.where((side > 0)[:, None], lo < px[:, None], hi > px[:, None])
    return np.where(hit.any(1) & ok, hit.argmax(1), -1), px

def scores(f):
    c = lambda x: x.clip(-3, 3).fillna(0)
    return {"толпа": -c(f.crowd_z),
            "толпа+премия": -(c(f.crowd_z) + c(f.prem_z)) / 2,
            "толпа+премия+топ": (-c(f.crowd_z) - c(f.prem_z) + c(f.top_z)) / 3,
            "всё": (-c(f.crowd_z) - c(f.crowd_d) - c(f.prem_z) + c(f.top_z) - c(f.top_d) + c(f.spot24)) / 6}

def job(a):
    s, lo, hi = a
    f = pd.read_pickle(f"data/research/pos_{s}.pkl"); m5, fu = load(f"{s}USDT_5m"), load(f"{s}USDT_funding")
    f = f[(f.open_time >= ms(lo)) & (f.open_time < ms(hi))]; out = []
    for name, sc in scores(f).items():
        for q in (.85, .95):
            thr = sc.abs().rolling(24 * 60, min_periods=24 * 20).quantile(q).shift()
            g = f[(sc.abs() > thr)]; side = np.sign(sc[g.index]).to_numpy().astype(int)
            t = g.open_time.to_numpy() + 3_600_000; atr = g.atr.to_numpy()
            for off in (None, 0., .25):
                if off is None: e, sd, A, idx = t, side, atr, np.arange(len(g))
                else:
                    k, px = limit_entry(m5, t, side, g.close.to_numpy(), atr, off); idx = np.flatnonzero(k >= 0)
                    e, sd, A = t[idx] + k[idx] * 300_000, side[idx], atr[idx]
                for i, ex in enumerate(EX):
                    r = outcomes(m5, fu, e, sd, A, ex)
                    net = r.net.to_numpy().copy()
                    if off is not None:
                        # вход по лимитке, стоп/тейк от неё же; грубо: разница цены входа + комиссия мейкера
                        net += sd * (r.entry.to_numpy() - px[idx]) / px[idx] + TAKER + SLIPPAGE - MAKER
                    j = np.flatnonzero(np.isfinite(net)); j = j[no_overlap(e[j], r.exit_ms.to_numpy()[j])]
                    out.append(pd.DataFrame({"sig": name, "q": q, "вход": "рынок" if off is None else f"лимит {off}", "e": f"{ex.tp}/{ex.sl}/{ex.hours}",
                        "t": e[j], "sym": s, "reg": g.regime.to_numpy()[idx][j], "side": sd[j], "net": net[j]}))
    d = pd.concat(out); d["wk"] = d.t // 604_800_000
    return d

if __name__ == "__main__":
    t0 = time.time(); pd.set_option("display.width", 220)
    with ProcessPoolExecutor(5) as p: d = pd.concat(p.map(job, [(s, "2022-01-01", "2025-01-01") for s in SYMS]))
    d.to_pickle("data/research/composite.pkl")
    a = table(d, ["sig", "q", "вход", "e"])
    print("вариантов", len(a), "t>2:", (a.t > 2).sum(), "медиана t", a.t.median().round(2))
    print(a.sort_values("t", ascending=False).head(16).round(1).to_string())
    print(a.groupby(level=[0, 1, 2])[["n", "win", "bps", "t"]].mean().round(1).to_string())
    b = a.t.idxmax(); z = d[(d.sig == b[0]) & (d.q == b[1]) & (d["вход"] == b[2]) & (d.e == b[3])]
    for k in (["sym"], ["reg"], ["side"]): print(table(z, k).round(1).to_string())
    print(round(time.time() - t0), "s")
