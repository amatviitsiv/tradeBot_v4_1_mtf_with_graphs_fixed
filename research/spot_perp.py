"""Варианты "спот + фьючерс": ротация по funding, квартальные фьючерсы, две биржи."""
import json, re, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import numpy as np, pandas as pd
import research.universe as U
from research.universe_data import WEB, listing
from tradebot.data_loader import KLINE_COLS, _fetch_zip, _read_csv, load
D, CAP = 365, 1.5       # капитал на 1 номинала: спот + залог 50%

def yr(r, a="2022"): return (100 * r[a:].groupby(r[a:].index.year).sum()).round(1).to_dict()
def line(r):
    r = r["2022":]; e = (1 + r).cumprod(); return {"год.%": 100 * (e.iloc[-1] ** (D / len(e)) - 1), "просадка%": 100 * (1 - e / e.cummax().clip(lower=1)).max(), "Sharpe": r.mean() / r.std() * D ** .5} | yr(r)

def rotation():
    s = pd.read_pickle("data/universe/s.pkl"); t = s.open_time.astype("int64"); t = t.where(t < 10**14, t // 1000)
    s["day"] = pd.to_datetime(t, unit="ms"); sp = s.pivot_table(index="day", columns="sym", values="close").reindex(U.C.index)
    sv = s.pivot_table(index="day", columns="sym", values="quote_volume").reindex(U.C.index).rolling(30, min_periods=20).mean()
    m = {p: re.sub(r"^10+(?=[A-Z])", "", p) for p in U.C}; cols = [p for p in U.C if m[p] in sp]
    S = sp[[m[p] for p in cols]].set_axis(cols, axis=1); V = sv[[m[p] for p in cols]].set_axis(cols, axis=1); C = U.C[cols]; F = U.F[cols]
    ratio = C / S; mult = ratio.median(); good = (ratio / mult - 1).abs() < .10   # чужая монета с тем же тикером отсеется
    edge = (S.pct_change(fill_method=None) - C.pct_change(fill_method=None) + F)
    ok = good & (V > 2e6) & (U.RANK[cols] <= 100) & (U.AGE[cols] > 30)
    # Монета пропала со спота или с фьючерса: выходим по последней общей цене.
    rows = {}
    for look in (7, 30):
        sig = F.rolling(look).mean() * D
        for n in (5, 10, 20):
            for lo in (.10, .20):
                hold, W = set(), np.zeros((len(C), len(cols))); A, K = sig.to_numpy(), ok.to_numpy()
                for i in range(len(C)):
                    a = np.where(K[i], A[i], -9); hold = {j for j in hold if a[j] > lo / 4}
                    for j in np.argsort(-a):
                        if len(hold) >= n or a[j] < lo: break
                        hold.add(int(j))
                    W[i, list(hold)] = 1 / n
                w = pd.DataFrame(W, C.index, cols); h = w.shift().fillna(0)
                for cost in (.0025,):
                    r = ((h * edge.fillna(0)).sum(axis=1) - w.diff().abs().sum(axis=1).shift().fillna(0) * cost) / CAP
                    rows[f"топ{n}, среднее {look}д, вход>{lo:.0%}"] = line(r) | {"занято%": 100 * w.sum(axis=1)["2022":].mean(), "оборот/год": w.diff().abs().sum(axis=1)["2022":].mean() * D, "худший день%": 100 * r["2022":].min()}
    b = (edge["BTCUSDT"].fillna(0)) / CAP; rows["BTC всегда"] = line(b)
    print("Ротация по funding: спот + шорт, на капитал, издержки 0.25% с каждой смены"); print(pd.DataFrame(rows).T.round(2).to_string())

def quarterly():
    print("\nКвартальные: купить спот, продать квартальный за ~90 дней, держать до экспирации (доход годовых на капитал)")
    out = []
    for coin in ("BTC", "ETH"):
        spot = load(f"{coin}USDT_spot"); sp = pd.Series(spot.open.to_numpy(), pd.to_datetime(spot.open_time, unit="ms"))
        def one(q):
            fr = []
            for key in listing(f"data/futures/um/monthly/klines/{coin}USDT_{q}/1d/"):
                if key.endswith(".zip"): fr.append(_read_csv(_fetch_zip(f"{WEB}/{key}", Path("data/universe/raw/q") / key.split("/")[-1]), KLINE_COLS))
            return pd.concat(fr).drop_duplicates("open_time").sort_values("open_time") if fr else None
        qs = [f"{y}{d}" for y, d in [(y, d) for y in range(22, 27) for d in {22: ("0325", "0624", "0930", "1230"), 23: ("0331", "0630", "0929", "1229"), 24: ("0329", "0628", "0927", "1227"), 25: ("0328", "0627", "0926", "1226"), 26: ("0327", "0626", "0925", "1225")}[y]]]
        with ThreadPoolExecutor(10) as p: data = dict(zip(qs, p.map(one, qs)))
        for q, d in data.items():
            if d is None: continue
            x = pd.Series(d.open.to_numpy(), pd.to_datetime(d.open_time, unit="ms")); exp = pd.Timestamp("20" + q); t = exp - pd.Timedelta(days=88); t = max(t, x.index[0])
            if t not in x.index or t not in sp.index: continue
            days = (exp - t).days; basis = x[t] / sp[t] - 1; net = (basis - .0012 * 2 - .0007) / CAP
            out.append((coin, exp.year, 100 * basis * D / days, 100 * net * D / days))
    o = pd.DataFrame(out, columns=["coin", "год", "базис", "чисто"]); print(o.groupby(["coin", "год"])[["базис", "чисто"]].mean().round(2).unstack(0).to_string()); print("кварталов в минусе:", (o["чисто"] < 0).sum(), "из", len(o))

def bybit(sym, start=1640995200000):
    p = Path(f"data/universe/bybit_{sym}.pkl")
    if p.exists(): return pd.read_pickle(p)
    end, rows = int(time.time() * 1000), []
    while end > start:
        r = json.load(urllib.request.urlopen(f"https://api.bybit.com/v5/market/funding/history?category=linear&symbol={sym}&limit=200&endTime={end}", timeout=30))["result"]["list"]
        if not r: break
        rows += [(int(x["fundingRateTimestamp"]), float(x["fundingRate"])) for x in r]; end = rows[-1][0] - 1
    d = pd.DataFrame(rows, columns=["time", "rate"]).drop_duplicates("time"); s = d.rate.groupby(pd.to_datetime(d.time - 1, unit="ms").dt.floor("D")).sum(); s.to_pickle(p); return s

def hyper(coin):
    p = Path(f"data/universe/hl_{coin}.pkl")
    if p.exists(): return pd.read_pickle(p)
    t, rows = int(pd.Timestamp("2025-01-01").value // 10**6), []
    while True:
        q = urllib.request.Request("https://api.hyperliquid.xyz/info", data=json.dumps({"type": "fundingHistory", "coin": coin, "startTime": t}).encode(), headers={"Content-Type": "application/json"})
        r = json.load(urllib.request.urlopen(q, timeout=30))
        if not r: break
        rows += [(x["time"], float(x["fundingRate"])) for x in r]; t = r[-1]["time"] + 1; time.sleep(1)
        if len(r) < 500: break
    d = pd.DataFrame(rows, columns=["time", "rate"]); s = d.rate.groupby(pd.to_datetime(d.time - 60_000, unit="ms").dt.floor("D")).sum(); s.to_pickle(p); return s

def two_venues():
    def test(a, b, enter=.10, leave=.02, cost=.0028):
        """Номинал 1 на каждой бирже, залог 50% на каждой: капитал 1. Расхождение цен не учтено."""
        x = pd.concat([a, b], axis=1, keys="ab").dropna(); g = (x.a - x.b); s = g.rolling(7).mean() * D; pos, P = 0, []
        for v in s:
            if pos == 0 and abs(v) > enter: pos = np.sign(v)
            elif pos and v * pos < leave: pos = 0
            P.append(pos)
        P = pd.Series(P, x.index); return P.shift().fillna(0) * g - P.diff().abs().fillna(0) * cost / 2, P.abs().mean()
    coins = [c + "USDT" for c in "BTC ETH SOL XRP DOGE BNB LINK AVAX ADA LTC".split()]
    with ThreadPoolExecutor(5) as p: B = dict(zip(coins, p.map(bybit, coins)))
    R = {}
    for c in coins: R[c], _ = test(U.F[c]["2022":U.C.index[-1]], B[c])
    R = pd.DataFrame(R).fillna(0); print("\nBinance против Bybit, вход при разнице >10% годовых; % на капитал по годам"); print(pd.DataFrame({c: yr(R[c]) for c in R} | {"10 монет поровну": yr(R.mean(axis=1))}).T.to_string())
    for c in ("BTC", "ETH", "SOL"):
        h = hyper(c); a = U.F[c + "USDT"].reindex(h.index).dropna(); r, u = test(h.reindex(a.index), a); print("Hyperliquid против Binance", c, "funding HL/Binance, годовых:", {y: (round(100 * g.mean() * D, 1), round(100 * a[str(y)].mean() * D, 1)) for y, g in h.groupby(h.index.year)}, "схема:", yr(r, "2025"), f"в позиции {u:.0%}")

if __name__ == "__main__":
    pd.set_option("display.width", 230); rotation(); quarterly(); two_venues()
