import numpy as np, pandas as pd
from research.scan_signals import D, SYMS, ms, EXITS, trades
from research.wf_model import stat
from tradebot.regime import REGIMES
for f in D.values():
    f["imbz"] = (f.imb - f.imb.rolling(720).mean()) / f.imb.rolling(720).std()
    f["imb1"] = 2*f.taker_base/f.volume-1
C = {
 "imbz>2": lambda f: (f.imbz > 2, f.imbz < -2),
 "imbz>2 & brk48": lambda f: ((f.imbz > 2) & (f.close > f.hh48), (f.imbz < -2) & (f.close < f.ll48)),
 "imbz>1 & brk48_vol": lambda f: ((f.imbz > 1) & (f.close > f.hh48) & (f.vol_z > 2), (f.imbz < -1) & (f.close < f.ll48) & (f.vol_z > 2)),
 "brk48_vol btc-agree": lambda f: ((f.btc_trend > 0) & (f.close > f.hh48) & (f.vol_z > 2), (f.btc_trend < 0) & (f.close < f.ll48) & (f.vol_z > 2)),
 "pull z24 btc>0": lambda f: ((f.btc_trend > 0) & (f.z24 < -1.5), (f.btc_trend < 0) & (f.z24 > 1.5)),
 "pull z24 btc>1.2": lambda f: ((f.btc_trend > 1.2) & (f.z24 < -1.5), (f.btc_trend < -1.2) & (f.z24 > 1.5)),
 "pull + imb turn": lambda f: ((f.btc_trend > .5) & (f.z24 < -1) & (f.imb1 > .05), (f.btc_trend < -.5) & (f.z24 > 1) & (f.imb1 < -.05)),
 "fund<0 & z72<-1": lambda f: ((f.fund < 0) & (f.z72 < -1), (f.fund > .0002) & (f.z72 > 1)),
 "fund<0 & up move": lambda f: ((f.fund < 0) & (f.move > 1), (f.fund > .0002) & (f.move < -1)),
}
for n, fn in C.items():
    for ei in (2, 3):
        t = pd.concat([trades(s, fn, ei, ms("2022-01-01"), ms("2025-01-01")) for s in SYMS])
        print("##", n, EXITS[ei].tp, stat(t))
        for (r, s), g in t.groupby(["reg", "side"]):
            y = pd.to_datetime(g.t, unit="ms").dt.year
            print(f"   {r:10s} {s:2d}", stat(g), "years", (g.net.groupby(y).mean() * 1e4).round().tolist())
