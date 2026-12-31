"""Дневные свечи и funding ВСЕХ USDT-фьючерсов Binance, включая удалённые (без ошибки выжившего).

    python -m research.universe_data k|f     # свечи и funding с 2021-09
    python -m research.universe_data k0|f0   # то же за 2019-09..2021-08 (нетронутый период)
    python -m research.universe_data s       # дневной спот с 2021-09
"""
import re, sys, time, urllib.parse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
import numpy as np, pandas as pd
from tradebot.data_loader import _fetch_zip, _get, _read_csv, KLINE_COLS

S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
WEB, OUT = "https://data.binance.vision", Path("data/universe")

def listing(prefix, delim=""):
    keys, marker = [], ""
    while True:
        q = urllib.parse.urlencode({"prefix": prefix, "delimiter": delim, "marker": marker})
        x = _get(f"{S3}?{q}").decode()
        got = re.findall(r"<Prefix>([^<]+)</Prefix>", x)[1:] if delim else re.findall(r"<Key>([^<]+)</Key>", x)
        keys += got
        if "<IsTruncated>true" not in x or not got: return keys
        nm = re.search(r"<NextMarker>([^<]+)", x); marker = nm.group(1) if nm else got[-1]

def root(kind):
    return {"k": "data/futures/um/monthly/klines/", "f": "data/futures/um/monthly/fundingRate/",
            "s": "data/spot/monthly/klines/"}[kind[0]]

def chunk(a):
    syms, kind = a
    def one(s):
        path = root(kind) + f"{s}/" + ("" if kind[0] == "f" else "1d/")
        out = []
        for key in listing(path):
            m = re.search(r"-(\d{4}-\d{2})\.zip$", key)
            if m and (m.group(1) < "2021-09") == kind.endswith("0"):
                b = _fetch_zip(f"{WEB}/{urllib.parse.quote(key)}", OUT / "raw" / kind[0] / key.split("/")[-1])
                out.append(_read_csv(b, KLINE_COLS if kind[0] != "f" else ["time", "hours", "rate"]))
        return pd.concat(out).assign(sym=s) if out else None
    with ThreadPoolExecutor(20) as p: r = [x for x in p.map(one, syms) if x is not None]
    return pd.concat(r) if r else pd.DataFrame()

if __name__ == "__main__":
    t0 = time.time(); kind = sys.argv[1]; OUT.mkdir(parents=True, exist_ok=True)
    syms = [k.rstrip("/").split("/")[-1] for k in listing(root(kind), "/")]
    syms = [s for s in syms if s.endswith("USDT")]
    if kind == "s":     # только монеты, у которых есть фьючерс (1000PEPE -> PEPE)
        perp = [k.rstrip("/").split("/")[-1] for k in listing(root("k"), "/")]
        syms = sorted(set(syms) & {re.sub(r"^10+(?=[A-Z])", "", p) for p in perp})
    print(kind, "символов:", len(syms), flush=True)
    with ProcessPoolExecutor(5) as p: d = pd.concat(p.map(chunk, [(syms[i::5], kind) for i in range(5)]))
    d.to_pickle(OUT / f"{kind}.pkl"); print(kind, d.shape, round(time.time() - t0), "s")
