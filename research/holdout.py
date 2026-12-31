"""Одна проверка зафиксированного правила на 2025 и 2026 (сигнал на них ещё не смотрели)."""
from concurrent.futures import ProcessPoolExecutor
import numpy as np, pandas as pd
from research.exact import job
from research.scan_positioning import SYMS, table
CORE, TH, OFF, E = ["BTC", "ETH", "SOL"], 1.1, .25, "1/2/24"

def line(d):
    w, l = d.net[d.net > 0], -d.net[d.net <= 0]
    return {"n": len(d), "win": 100 * (d.net > 0).mean(), "для нуля": 100 * l.mean() / (w.mean() + l.mean()), "bps": 1e4 * d.net.mean(),
            "PF": w.sum() / l.sum(), "t": (lambda x: x.mean() / x.std() * len(x) ** .5)(d.groupby("wk").net.sum())}

if __name__ == "__main__":
    pd.set_option("display.width", 220)
    train = pd.read_pickle("data/research/exact.pkl")
    pick = lambda d: d[(d.th == TH) & (d.off == OFF) & (d.e == E)]
    tr = pick(train); tr = tr[tr.sym.isin(CORE)]
    print("2022-2024 по режимам"); print(table(tr, ["reg"]).round(1).to_string())
    m = tr.groupby("reg").net.mean() * 1e4; keep = list(m[m >= 2].index); print("ОСТАВЛЕНЫ:", keep)
    with ProcessPoolExecutor(10) as p:
        a = [p.submit(job, (s, "2025-01-01", "2026-12-25", 0)) for s in SYMS]; d = pd.concat(x.result() for x in a)
    d.to_pickle("data/research/holdout.pkl"); d["y"] = pd.to_datetime(d.t, unit="ms").dt.year
    h = pick(d); c = h[h.sym.isin(CORE)]; k = c[c.reg.isin(keep)]; T = tr[tr.reg.isin(keep)]
    rows = {"подбор 2022-24": T, "2025": k[k.y == 2025], "2026": k[k.y == 2026], "2025-26": k,
            "2025-26 все режимы": c, "2025-26 BNB+XRP": h[~h.sym.isin(CORE)]}
    print(pd.DataFrame({n: line(x) for n, x in rows.items()}).T.round(2).to_string())
    k = k.assign(h=k.y.astype(str) + np.where(pd.to_datetime(k.t, unit="ms").dt.month > 6, "H2", "H1"))
    for by in ("h", "sym", "reg", "side"): print(pd.DataFrame({n: line(x) for n, x in k.groupby(by)}).T.round(2).to_string())
    print("Вся сетка на 2025-26, все монеты (справочно, не для выбора)")
    print(table(d, ["th", "off", "e"]).round(1).to_string())
