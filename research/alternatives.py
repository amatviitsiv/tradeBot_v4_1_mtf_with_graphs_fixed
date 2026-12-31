"""Известные схемы со стандартными параметрами из литературы, без подбора. Дневной шаг.

Сигнал на закрытии дня t, позиция с начала дня t+1. Издержки 7 б.п. с оборота, funding учтён.
"""
import json, urllib.request
import numpy as np, pandas as pd
from tradebot.data_loader import load

SYMS = [f"{s}USDT" for s in "BTC ETH SOL BNB XRP DOGE LINK AVAX ADA LTC".split()]
B3 = SYMS[:3]
COST, D = 0.0007, 365

def daily(sym):
    m = load(f"{sym}_5m"); day = pd.to_datetime(m.open_time, unit="ms").dt.floor("D")
    f = load(f"{sym}_funding"); fd = pd.to_datetime(f.time - 1, unit="ms").dt.floor("D")
    return m.close.groupby(day.values).last(), f.rate.groupby(fd.values).sum()

raw = {s: daily(s) for s in SYMS}
C = pd.DataFrame({s: v[0] for s, v in raw.items()}); F = pd.DataFrame({s: v[1] for s, v in raw.items()}).reindex(C.index).fillna(0)
R = C.pct_change(); LR = np.log(C).diff(); VOL = R.ewm(span=30, min_periods=20).std() * D ** .5

def pnl(w, cost=COST):
    w = w.fillna(0); h = w.shift().fillna(0)
    return (h * R).sum(axis=1) - (h * F).sum(axis=1) - w.diff().abs().sum(axis=1).shift().fillna(0) * cost

def target(w, vol=.15, cap=2.0):
    """Масштаб портфеля к целевой волатильности по прошлым 60 дням."""
    s = (vol / (pnl(w, 0).rolling(60, min_periods=30).std() * D ** .5)).clip(upper=5)
    w = w.mul(s, axis=0); g = w.abs().sum(axis=1)
    return w.mul((cap / g).clip(upper=1), axis=0)

def weekly(w): return w[w.index.dayofweek == 0].reindex(w.index).ffill()

def trend(cols, long_only=False):
    c = C[cols]; s = sum(np.sign(c.pct_change(n)) for n in (14, 28, 56)) / 3
    if long_only: s = s.clip(lower=0)
    return s / VOL[cols] / len(cols)

def cross(score, k=3):
    r = score.rank(axis=1); n = score.notna().sum(axis=1)
    w = r.gt(n - k, axis=0).astype(float) - r.le(k).astype(float)
    return weekly(w.where(score.notna()) / (2 * k))

def pair(a, b, n=30):
    x = np.log(C[a] / C[b]); z = (x - x.rolling(n).mean()) / x.rolling(n).std()
    pos, out = 0, []
    for v in z:
        if pos == 0 and abs(v) > 2: pos = -np.sign(v)
        elif pos and v * pos > 0: pos = 0
        out.append(pos)
    p = pd.Series(out, z.index, dtype=float)
    return pd.DataFrame({a: p / 2, b: -p / 2}).reindex(columns=C.columns)

def dvol(cur):
    out, end = [], int(C.index[-1].value // 10**6)
    start = int(pd.Timestamp("2021-12-01").value // 10**6)
    while end and end > start:
        u = f"https://www.deribit.com/api/v2/public/get_volatility_index_data?currency={cur}&start_timestamp={start}&end_timestamp={end}&resolution=43200"
        r = json.load(urllib.request.urlopen(u, timeout=30))["result"]; out += r["data"]; end = r.get("continuation")
    s = pd.DataFrame(out).drop_duplicates(0).set_index(0).sort_index()[4]; t = pd.to_datetime(s.index, unit="ms")
    return s.groupby(t.floor("D")).last() / 100

def straddle(sym, cur, spread=.02, offset=0):
    """Продажа месячного ATM-стрэддла по DVOL минус 2 п. волатильности, ежедневный дельта-хедж.
    Доход в долях номинала (залог 100%)."""
    from scipy.stats import norm
    iv = dvol(cur).reindex(C.index).ffill(); s = C[sym]; out = pd.Series(0.0, C.index); i = s.index.get_loc("2022-01-01") + offset
    val = lambda x, k, t, v: ((x * (2 * norm.cdf((np.log(x / k) + v * v * t / 2) / (v * t ** .5)) - 1)
                               - k * (2 * norm.cdf((np.log(x / k) - v * v * t / 2) / (v * t ** .5)) - 1)) if t > 0 else abs(x - k))
    dlt = lambda x, k, t, v: 2 * norm.cdf((np.log(x / k) + v * v * t / 2) / (v * t ** .5)) - 1 if t > 0 else np.sign(x - k)
    while i + 30 < len(s):
        k = s.iloc[i]; v0 = iv.iloc[i] - spread; old = val(k, k, 30 / D, v0); h = dlt(k, k, 30 / D, v0)
        out.iloc[i] -= .0006 + abs(h) * COST
        for d in range(1, 31):
            x, t = s.iloc[i + d], (30 - d) / D; v = iv.iloc[i + d]
            new = val(x, k, t, v); out.iloc[i + d] += (-(new - old) + h * (x - s.iloc[i + d - 1])) / k
            nh = dlt(x, k, t, v) if d < 30 else 0; out.iloc[i + d] -= abs(nh - h) * COST * x / k; old, h = new, nh
        i += 30
    return out

def stat(r):
    r = r["2022":"2026-12-24"]; e = (1 + r).cumprod(); w = r.resample("W").sum()
    y = {str(k): 100 * ((1 + g).prod() - 1) for k, g in r.groupby(r.index.year)}
    return {"год.%": 100 * (e.iloc[-1] ** (D / len(e)) - 1), "просадка%": 100 * (1 - e / e.cummax().clip(lower=1)).max(),
            "Sharpe": r.mean() / r.std() * D ** .5, "t": r.mean() / r.std() * len(r) ** .5, "недель+%": 100 * (w > 0).mean()} | y

if __name__ == "__main__":
    pd.set_option("display.width", 220); f7 = F.rolling(7).mean()
    S = {"BTC купить и держать": pnl(C[["BTCUSDT"]] * 0 + 1),
         "Тренд long/short, 10 монет": pnl(target(trend(SYMS))), "Тренд long/short, BTC+ETH+SOL": pnl(target(trend(B3))),
         "Тренд только long, 10 монет": pnl(target(trend(SYMS, True))), "Тренд только long, BTC+ETH+SOL": pnl(target(trend(B3, True))),
         "Тренд только long, BTC": pnl(target(trend(B3[:1], True))),
         "Сильные против слабых 28д": pnl(target(cross(C.pct_change(28)))), "Сильные против слабых 7д": pnl(target(cross(C.pct_change(7)))),
         "Funding между монетами": pnl(target(cross(-f7))), "Низкая волатильность": pnl(target(cross(-VOL))),
         "Пара ETH/BTC возврат": pnl(target(pair("ETHUSDT", "BTCUSDT"))), "Пара SOL/ETH возврат": pnl(target(pair("SOLUSDT", "ETHUSDT"))),
         "Пара LTC/BTC возврат": pnl(target(pair("LTCUSDT", "BTCUSDT"))),
         "Продажа волатильности BTC": straddle("BTCUSDT", "BTC"), "Продажа волатильности ETH": straddle("ETHUSDT", "ETH")}
    T = pd.DataFrame({k: stat(v) for k, v in S.items()}).T.round(2); print(T.to_string())
    pd.DataFrame(S).to_pickle("data/research/alternatives.pkl")
    print(pd.DataFrame(S)["2022":].corr().round(2).iloc[:, [0, 1, 3, 6, 8, 10, 13]].to_string())
