"""Точный лимитный вход для сигнала "толпа + премия". Выбор - только на 2022-2024."""
import sys, time
from concurrent.futures import ProcessPoolExecutor
import numpy as np, pandas as pd
from research.scan_positioning import SYMS, table, ms
from tradebot.data_loader import load
from tradebot.simulator import Exit, limit_outcomes, no_overlap, outcomes
EX = [Exit(1, 2, 24), Exit(1, 3, 48), Exit(1.5, 3, 48), Exit(2, 4, 48)]

def job(a):
    s, lo, hi, shift = a
    f = pd.read_pickle(f"data/research/pos_{s}.pkl"); m5, fu = load(f"{s}USDT_5m"), load(f"{s}USDT_funding")
    f = f[(f.open_time >= ms(lo)) & (f.open_time < ms(hi))].reset_index(drop=True); out = []
    sc = -(f.crowd_z.clip(-3, 3) + f.prem_z.clip(-3, 3)) / 2
    sc = pd.Series(np.roll(sc.to_numpy(), shift), index=f.index)
    for th in (.8, 1.1, 1.4):
        g = f[sc.abs() > th]; side = np.sign(sc[g.index]).to_numpy().astype(int)
        t, atr, c = g.open_time.to_numpy() + 3_600_000, g.atr.to_numpy(), g.close.to_numpy()
        for off in ((None, 0.05, .25) if not shift else (.25,)):
            for ex in EX:
                r = (outcomes(m5, fu, t, side, atr, ex).assign(row=np.arange(len(t))) if off is None
                     else limit_outcomes(m5, fu, t, side, c - side * off * atr, atr, ex, 12))
                r = r[r.net.notna()].sort_values("entry_ms"); r = r[no_overlap(r.entry_ms.to_numpy(), r.exit_ms.to_numpy())]
                out.append(pd.DataFrame({"th": th, "off": -1 if off is None else off, "e": f"{ex.tp}/{ex.sl}/{ex.hours}", "t": r.entry_ms, "sym": s,
                                         "reg": g.regime.to_numpy()[r.row], "side": r.side, "net": r.net}))
    d = pd.concat(out); d["wk"] = d.t // 604_800_000
    return d

if __name__ == "__main__":
    t0 = time.time(); pd.set_option("display.width", 220); K = ["th", "off", "e"]; L, H = "2022-01-01", "2025-01-01"
    shifts = [2000 + 2300 * i for i in range(10)]
    with ProcessPoolExecutor(10) as p:
        fa = [p.submit(job, (s, L, H, 0)) for s in SYMS]; fn = [[p.submit(job, (s, L, H, k)) for s in SYMS] for k in shifts]
        d = pd.concat(x.result() for x in fa); null = [table(pd.concat(x.result() for x in q), K).t for q in fn]
    d.to_pickle("data/research/exact.pkl")
    print(table(d, K).round(1).to_string())
    print("шум (сдвиг), макс t по сетке off=0.25:", [round(x.max(), 2) for x in null], "средний bps/t:", round(np.mean([x.mean() for x in null]), 2))
    z = d[(d.th == 1.1) & (d.off == .25) & (d.e == "1/3/48")]
    print("--- th1.1 off.25 1/3/48"); [print(table(z, k).round(1).to_string()) for k in (["sym"], ["reg"], ["reg", "side"])]
    z = z[z.sym.isin(["BTC", "ETH", "SOL"])]; print("BTC+ETH+SOL"); print(table(z, ["reg"]).round(1).to_string()); print(table(z.assign(a=1), ["a"]).round(1).to_string())
    print(round(time.time() - t0), "s")
