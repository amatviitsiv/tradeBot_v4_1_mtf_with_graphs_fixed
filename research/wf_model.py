"""Walk-forward: модель обучается на прошлом, оценивается на следующем квартале (2023-2024)."""
import sys, time
from concurrent.futures import ProcessPoolExecutor
import numpy as np, pandas as pd
from research.scan_signals import D, SYMS, ms, EXITS
from tradebot.simulator import no_overlap
from tradebot.regime import REGIMES

BASE = "atr_pct vol_ratio trend ret24 z24 z72 rsi2 rsi14 vol_z imb move fund btc_trend btc_z24 btc_ret24 relz".split()
def panel(lo, hi):
    P = []
    for s in SYMS:
        f = D[s].copy(); f["sym"] = s
        f["e50"] = (f.close - f.ema50) / f.atr; f["e200"] = (f.close - f.ema200) / f.atr
        f["imb24"] = 2 * f.taker_base.rolling(24).sum() / f.volume.rolling(24).sum() - 1
        f["imbz"] = (f.imb - f.imb.rolling(720).mean()) / f.imb.rolling(720).std()
        f["ret4"] = f.close.pct_change(4) / f.atr_pct; f["ret168"] = f.close.pct_change(168) / f.atr_pct
        f["hs"], f["hc"] = np.sin(f.hour / 24 * 6.283), np.cos(f.hour / 24 * 6.283)
        P.append(f[(f.open_time >= lo) & (f.open_time < hi)])
    p = pd.concat(P, ignore_index=True)
    g = p.groupby("open_time")
    for c in ("imbz", "z24", "ret4", "trend", "fund"): p["m_" + c] = g[c].transform("mean")
    return p
FE = BASE + "e50 e200 imb24 imbz ret4 ret168 hs hc m_imbz m_z24 m_ret4 m_trend m_fund".split()

def fit(a):
    kind, X, y, Xt = a
    if kind == "ridge":
        from sklearn.linear_model import Ridge
        m, s = np.nanmean(X, 0), np.nanstd(X, 0)
        n = lambda Z: np.nan_to_num(np.clip((Z - m) / s, -4, 4))
        return Ridge(alpha=len(X) * .05).fit(n(X), y).predict(n(Xt))
    from sklearn.ensemble import HistGradientBoostingRegressor as H
    return H(max_iter=120, learning_rate=.04, max_leaf_nodes=12, min_samples_leaf=1500,
             l2_regularization=50, random_state=0).fit(X, y).predict(Xt)

def walk(p, ei, start, end, pool):
    X = p[FE].to_numpy("float32"); t = p.open_time.to_numpy(); jobs, meta = [], []
    qs = [int(q.value // 10**6) for q in pd.date_range(start, end, freq="QS")]
    for a, b in zip(qs[:-1], qs[1:]):
        te = np.flatnonzero((t >= a) & (t < b))
        for side in "LS":
            y = (p[f"{side}{ei}"] / p.atr_pct).to_numpy()
            tr = np.flatnonzero((t < a - EXITS[ei].hours * 3_600_000) & np.isfinite(y) & (t % (3 * 3_600_000) == 0))
            for kind in ("ridge", "gb"):
                jobs.append((kind, X[tr], np.clip(y[tr], -6, 6), X[te])); meta.append((kind, side, te))
    P = {(k, s): np.full(len(p), np.nan) for k in ("ridge", "gb") for s in "LS"}
    for (k, s, te), r in zip(meta, pool.map(fit, jobs)): P[k, s][te] = r
    return P

def pick(p, sl, ss, ei, thr):
    out = []
    for sym, g in p.groupby("sym"):
        i = g.index.to_numpy(); L, S = sl[i], ss[i]
        side = np.where(L >= S, 1, -1); best = np.maximum(L, S)
        net = np.where(side > 0, g[f"L{ei}"], g[f"S{ei}"]); ex = np.where(side > 0, g[f"L{ei}x"], g[f"S{ei}x"])
        k = np.flatnonzero((best > thr) & np.isfinite(net))
        k = k[no_overlap(g.open_time.to_numpy()[k] + 3_600_000, ex[k])]
        out.append(pd.DataFrame({"t": g.open_time.to_numpy()[k], "sym": sym, "side": side[k], "reg": g.regime.to_numpy()[k], "net": net[k]}))
    return pd.concat(out)

def stat(t):
    if len(t) < 5: return "n<5"
    w = t.groupby(t.t // 604_800_000).net.sum()
    return f"n={len(t):5d} win={100*(t.net>0).mean():5.1f} bps={1e4*t.net.mean():7.1f} t={w.mean()/w.std()*len(w)**.5:5.2f}"

if __name__ == "__main__":
    t0 = time.time(); p = panel(ms("2022-01-01"), ms("2025-01-01"))
    with ProcessPoolExecutor(6) as pool:
        for ei in (2, 3):
            P = walk(p, ei, "2023-01-01", "2025-01-01", pool); ex = EXITS[ei]
            for k in ("ridge", "gb"):
                for thr in (0, .1, .2, .3):
                    t = pick(p, P[k, "L"], P[k, "S"], ei, thr)
                    y = pd.to_datetime(t.t, unit="ms").dt.year
                    print(f"{ex.tp}/{ex.sl} {k:5s} thr={thr}", stat(t), "| 2023", stat(t[y == 2023]), "| 2024", stat(t[y == 2024]))
                    if thr == .1:
                        for r in REGIMES: print("      ", r, stat(t[t.reg == r]))
    print(round(time.time() - t0), "s")
