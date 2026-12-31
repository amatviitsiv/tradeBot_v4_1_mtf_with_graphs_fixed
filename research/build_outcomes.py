"""Для каждого часа и каждого варианта выхода заранее считает исход long и short."""
import sys, time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradebot.data_loader import load
from tradebot.features import HOUR_MS, add_features, to_hourly
from tradebot.regime import classify
from tradebot.simulator import Exit, outcomes

SYMS = "BTC ETH SOL BNB XRP DOGE LINK AVAX ADA LTC".split()
EXITS = [Exit(1, 1, 24), Exit(1, 2, 24), Exit(1.5, 3, 48), Exit(2, 4, 48), Exit(2, 2, 48),
         Exit(3, 3, 72), Exit(3, 6, 72), Exit(4, 2, 72)]

def job(sym):
    m5, fund = load(f"{sym}USDT_5m"), load(f"{sym}USDT_funding")
    f = add_features(to_hourly(m5))
    f["regime"] = classify(f)
    entry = f["open_time"].to_numpy() + HOUR_MS
    ft = fund["time"].to_numpy(); fr = fund["rate"].rolling(9).mean().to_numpy()
    f["fund"] = fr[np.maximum(np.searchsorted(ft, entry, "right") - 1, 0)]
    for i, ex in enumerate(EXITS):
        for name, s in (("L", 1), ("S", -1)):
            r = outcomes(m5, fund, entry, np.full(len(f), s), f["atr"].to_numpy(), ex)
            f[f"{name}{i}"] = r["net"].to_numpy(); f[f"{name}{i}x"] = r["exit_ms"].to_numpy()
    f.to_pickle(f"data/research/{sym}.pkl")
    return sym

if __name__ == "__main__":
    t = time.time(); Path("data/research").mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(5) as p:
        print(list(p.map(job, SYMS)), round(time.time() - t), "s")
