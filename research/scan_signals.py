"""Перебор семейств сигналов по режимам. Смотрит ТОЛЬКО на 2022-2024."""
import sys
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradebot.regime import REGIMES
from tradebot.simulator import no_overlap
from research.build_outcomes import EXITS, SYMS

ms = lambda s: pd.Timestamp(s).value // 10**6
D = {s: pd.read_pickle(f"data/research/{s}.pkl") for s in SYMS}
BTC = D["BTC"].set_index("open_time")
for s, f in D.items():
    b = BTC.reindex(f["open_time"])
    f["btc_trend"], f["btc_z24"], f["btc_ret24"] = b["trend"].values, b["z24"].values, b["ret24"].values
    rel = np.log(f["close"].values / b["close"].values); rel = pd.Series(rel)
    f["relz"] = ((rel - rel.rolling(72).mean()) / rel.rolling(72).std()).values

# имя: (маска long, маска short)
SIG = {
 "all": lambda f: (f.z24 > -99, f.z24 > -99),
 "rev_z24>2": lambda f: (f.z24 < -2, f.z24 > 2),
 "rev_z24>3": lambda f: (f.z24 < -3, f.z24 > 3),
 "rev_z72>2.5": lambda f: (f.z72 < -2.5, f.z72 > 2.5),
 "rev_rsi2": lambda f: (f.rsi2 < 5, f.rsi2 > 95),
 "rev_rsi14": lambda f: (f.rsi14 < 25, f.rsi14 > 75),
 "rev_bar>2atr": lambda f: (f.move < -2, f.move > 2),
 "rev_bar_vol": lambda f: ((f.move < -2) & (f.vol_z > 4), (f.move > 2) & (f.vol_z > 4)),
 "brk48": lambda f: (f.close > f.hh48, f.close < f.ll48),
 "brk48_vol": lambda f: ((f.close > f.hh48) & (f.vol_z > 2), (f.close < f.ll48) & (f.vol_z > 2)),
 "mom_bar": lambda f: (f.move > 1.5, f.move < -1.5),
 "pull_trend": lambda f: ((f.trend > .8) & (f.z24 < -1.5), (f.trend < -.8) & (f.z24 > 1.5)),
 "pull_btc": lambda f: ((f.btc_trend > .8) & (f.z24 < -1.5), (f.btc_trend < -.8) & (f.z24 > 1.5)),
 "relz_rev": lambda f: (f.relz < -2.5, f.relz > 2.5),
 "relz_mom": lambda f: (f.relz > 2.5, f.relz < -2.5),
 "fund_contra": lambda f: (f.fund < -.0001, f.fund > .0003),
 "imb_mom": lambda f: (f.imb > .08, f.imb < -.08),
 "imb_rev": lambda f: (f.imb < -.08, f.imb > .08),
 "h21": lambda f: (f.hour == 20, f.hour == 20),
}

def trades(sym, fn, ei, lo, hi):
    f = D[sym]; L, S = fn(f); out = []
    for m, n, s in ((L, "L", 1), (S, "S", -1)):
        k = np.flatnonzero(m.to_numpy() & (f.open_time >= lo).to_numpy() & (f.open_time < hi).to_numpy()
                           & f[f"{n}{ei}"].notna().to_numpy())
        k = k[no_overlap(f.open_time.to_numpy()[k] + 3_600_000, f[f"{n}{ei}x"].to_numpy()[k])]
        out.append(pd.DataFrame({"t": f.open_time.to_numpy()[k], "sym": sym, "side": s,
                                 "reg": f.regime.to_numpy()[k], "net": f[f"{n}{ei}"].to_numpy()[k]}))
    return pd.concat(out)

if __name__ == "__main__":
    lo, hi = ms("2022-01-01"), ms("2025-01-01"); rows = []
    for name, fn in SIG.items():
        for ei, ex in enumerate(EXITS):
            t = pd.concat([trades(s, fn, ei, lo, hi) for s in SYMS])
            t["y"] = pd.to_datetime(t.t, unit="ms").dt.year
            t["wk"] = t.t // (7 * 86_400_000)
            for (reg, side), g in t.groupby(["reg", "side"]):
                w = g.groupby("wk").net.sum()   # недели, иначе одна распродажа считается 10 раз
                yr = g.groupby("y").net.mean() * 1e4
                rows.append((reg, side, name, f"{ex.tp}/{ex.sl}/{ex.hours}", len(g), (g.net > 0).mean() * 100,
                             g.net.mean() * 1e4, w.mean() / w.std() * np.sqrt(len(w)),
                             *[yr.get(y, np.nan) for y in (2022, 2023, 2024)]))
    r = pd.DataFrame(rows, columns="reg side sig exit n win bps t y22 y23 y24".split()).round(1)
    r.to_csv("data/research/scan.csv", index=False)
    pd.set_option("display.width", 200)
    print("вариантов:", len(r), " с t>2:", (r.t > 2).sum(), " t>3:", (r.t > 3).sum(), " t<-2:", (r.t < -2).sum())
    b = r[r.sig == "all"]; print(b[b.exit.isin(["1/2/24", "2/4/48"])].to_string(index=False))
    for reg in REGIMES:
        for side in (1, -1):
            q = r[(r.reg == reg) & (r.side == side) & (r.n > 150) & (r.sig != "all")]
            print(q.sort_values("t", ascending=False).head(7).to_string(index=False)); print()
