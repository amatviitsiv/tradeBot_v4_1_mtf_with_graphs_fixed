"""Перебор сигналов позиционирования на 2022-2024 + тот же перебор на сдвинутых сигналах."""
import time
from concurrent.futures import ProcessPoolExecutor
import numpy as np, pandas as pd
from research.build_outcomes import EXITS
from tradebot.data_loader import load
from tradebot.positioning import add_positioning
from tradebot.regime import REGIMES
from tradebot.simulator import no_overlap

SYMS = "BTC ETH SOL BNB XRP".split(); EX = [0, 1, 2, 3, 4]
ms = lambda s: pd.Timestamp(s).value // 10**6
ONE = "oi4 oi24 crowd_z top_z acc_z crowd_d top_d smart prem_z spot4 spot24 perp4 perp24 flow_gap4 flow_gap24".split()

def build(s):
    f = add_positioning(pd.read_pickle(f"data/research/{s}.pkl"), load(f"{s}USDT_metrics"), load(f"{s}USDT_spot"), load(f"{s}USDT_premium"))
    f.to_pickle(f"data/research/pos_{s}.pkl"); return s, f[f.open_time >= ms("2022-01-01")][ONE].notna().mean().min()

def signals(f):
    """Имя -> сторона (+1/-1/0)."""
    S = {}
    def two(n, x, cond=True): S[n] = np.where(cond & (x > 0), 1, np.where(cond & (x < 0), -1, 0))
    for c in ONE:
        for th in (1.5, 2.5):
            two(f"{c}>{th} за", f[c], f[c].abs() > th); two(f"{c}>{th} против", -f[c], f[c].abs() > th)
    r4, r24 = f.r4, f.r24z
    two("движение+OI растёт", r4, (r4.abs() > 1.5) & (f.oi4 > 1.5))
    two("против движения, OI растёт", -r4, (r4.abs() > 1.5) & (f.oi4 > 1.5))
    two("против движения, OI упал (вынос)", -r4, (r4.abs() > 1.5) & (f.oi4 < -1.5))
    two("против движения, OI обвал", -r4, (r4.abs() > 2) & (f.oi4 < -2.5))
    two("за движением, OI упал", r4, (r4.abs() > 1.5) & (f.oi4 < -1.5))
    two("толпа против движения -> за движением", r24, (r24.abs() > 1) & (f.crowd_z * np.sign(r24) < -1.5))
    two("толпа за движением -> против", -r24, (r24.abs() > 1) & (f.crowd_z * np.sign(r24) > 1))
    two("спот ведёт", f.spot4, (f.spot4.abs() > 1.5) & (f.flow_gap4 * np.sign(f.spot4) > 1))
    two("фьючерс без спота -> против", -f.perp4, (f.perp4.abs() > 1.5) & (f.flow_gap4 * np.sign(f.perp4) < -1))
    two("премия+толпа -> против", -f.prem_z, (f.prem_z.abs() > 1.5) & (f.crowd_z * np.sign(f.prem_z) > 1))
    two("топ против толпы", f.top_z, (f.top_z.abs() > 1) & (f.crowd_z * np.sign(f.top_z) < -1))
    two("откат в тренде + вынос OI", f.trend, (f.trend.abs() > .8) & (f.z24 * np.sign(f.trend) < -1) & (f.oi4 < -1))
    two("откат в тренде + толпа против", f.trend, (f.trend.abs() > .8) & (f.z24 * np.sign(f.trend) < -.5) & (f.crowd_z * np.sign(f.trend) < -1))
    two("тренд + спот", f.trend, (f.trend.abs() > .8) & (f.spot24 * np.sign(f.trend) > 1.5))
    return S

def run(a):
    sym, lo, hi, shift = a
    f = pd.read_pickle(f"data/research/pos_{sym}.pkl"); f = f[(f.open_time >= ms(lo)) & (f.open_time < ms(hi))]
    t = f.open_time.to_numpy() + 3_600_000; reg = f.regime.to_numpy(); out = []
    for name, side in signals(f).items():
        side = np.roll(side, shift)
        for e in EX:
            net = np.where(side > 0, f[f"L{e}"], f[f"S{e}"]); ex = np.where(side > 0, f[f"L{e}x"], f[f"S{e}x"])
            k = np.flatnonzero((side != 0) & np.isfinite(net)); k = k[no_overlap(t[k], ex[k])]
            out.append(pd.DataFrame({"sig": name, "e": e, "t": t[k], "sym": sym, "reg": reg[k], "side": side[k], "net": net[k]}))
    d = pd.concat(out); d["wk"] = d.t // 604_800_000
    return d

def table(d, by):
    g = d.groupby(by); w = d.groupby([*by, "wk"]).net.sum().groupby(by)
    r = pd.DataFrame({"n": g.size(), "win": g.net.apply(lambda x: (x > 0).mean() * 100), "bps": g.net.mean() * 1e4,
                      "t": w.mean() / w.std() * np.sqrt(w.size())})
    y = d.assign(y=pd.to_datetime(d.t, unit="ms").dt.year).groupby([*by, "y"]).net.mean().unstack() * 1e4
    return r.join(y)

if __name__ == "__main__":
    t0 = time.time(); pd.set_option("display.width", 220)
    with ProcessPoolExecutor(8) as p:
        print(list(p.map(build, SYMS)))
        d = pd.concat(p.map(run, [(s, "2022-01-01", "2025-01-01", 0) for s in SYMS])); d.to_pickle("data/research/pos_scan.pkl")
        A = table(d, ["sig", "e"]); A = A[A.n > 150]
        R = table(d, ["reg", "sig", "e"]); R = R[R.n > 100]
        shifts = [1500 + 1700 * i for i in range(12)]; null = []
        jobs = [(s, "2022-01-01", "2025-01-01", k) for k in shifts for s in SYMS]
        res = list(p.map(run, jobs))
        for i in range(len(shifts)):
            q = pd.concat(res[i * len(SYMS):(i + 1) * len(SYMS)]); a = table(q, ["sig", "e"]); b = table(q, ["reg", "sig", "e"])
            null.append((a[a.n > 150].t.max(), (a[a.n > 150].t > 2).sum(), b[b.n > 100].t.max(), (b[b.n > 100].t > 2).sum()))
    print("Проверено:", len(A), "| по режимам", len(R), "| выходы", {e: f"{EXITS[e].tp}/{EXITS[e].sl}/{EXITS[e].hours}" for e in EX})
    print("Реально: макс t, число t>2 | по режимам то же:", round(A.t.max(), 2), (A.t > 2).sum(), round(R.t.max(), 2), (R.t > 2).sum())
    print("Сдвинутые (шум):", [tuple(round(float(x), 2) for x in n) for n in null])
    print(A.sort_values("t", ascending=False).head(22).round(1).to_string())
    for r in REGIMES: print(r); print(R.loc[r].sort_values("t", ascending=False).head(8).round(1).to_string())
    print(round(time.time() - t0), "s")
