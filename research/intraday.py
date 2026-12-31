"""Внутридневные эффекты на BTC, ETH, SOL. Отбор смотрит только на 2022-2024; 2025-26 печатается отдельно."""
import numpy as np, pandas as pd
from tradebot.data_loader import load
from tradebot.features import to_hourly
S = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]; COST = .0007
H = {}
for s in S:
    h = to_hourly(load(f"{s}_5m")); h.index = pd.to_datetime(h.open_time, unit="ms"); H[s] = h
O = pd.DataFrame({s: H[s].open for s in S}); C = pd.DataFrame({s: H[s].close for s in S})
R = O.shift(-1) / O - 1                     # доход часа t от открытия до открытия
VOL = R.rolling(24 * 30).std().shift() * 24 ** .5
def pnl(w):                                  # w[t] известен к открытию часа t
    w = w.fillna(0); return ((w * R).sum(axis=1) - w.diff().abs().sum(axis=1) * COST) / len(S)
def st(r, a, b):
    d = r[a:b].resample("D").sum(); return [100 * d.mean() * 365, d.mean() / d.std() * 365 ** .5 if d.std() else 0]
hr = O.index.hour; dow = O.index.dayofweek; V = {}
M = lambda c: np.repeat(np.asarray(c)[:, None], len(S), axis=1)
def hold(sig_hour, sig, n):
    """Позиция sig, известная к часу sig_hour, держится n часов."""
    x = sig.where(M(hr == sig_hour)); return x.ffill(limit=n - 1).fillna(0) if n > 1 else x.fillna(0)
one = O * 0 + 1
for h in range(0, 24, 2): V[f"long {h:02d}-{(h+2)%24:02d} UTC"] = hold(h, one, 2)
for a, n in ((20, 4), (21, 3), (13, 7), (0, 8)): V[f"long с {a:02d} на {n}ч"] = hold(a, one, n)
for a in (0, 8, 13, 14, 16, 20):
    for back in (4, 8, 24):
        g = np.sign(O / O.shift(back) - 1)
        for n in (4, 8, 24): V[f"импульс {back}ч в {a:02d}, держать {n}ч"] = hold(a, g, n)
for back in (24, 48):
    z = (O / O.shift(back) - 1) / (VOL * (back / 24) ** .5)
    for th in (1, 2):
        for n in (8, 24): V[f"большой ход {back}ч>{th}σ за, {n}ч"] = hold(0, np.sign(z).where(z.abs() > th, 0), n)
day0 = O.where(M(hr == 0)).ffill()
for k in (.5, 1.0):                          # пробой от открытия дня на k дневных волатильностей
    up = C.shift() > day0 * (1 + k * VOL); dn = C.shift() < day0 * (1 - k * VOL)
    x = (up.astype(float) - dn.astype(float)).where(M(hr > 0), 0); x = x.replace(0, np.nan)
    V[f"пробой дня {k}σ до полуночи"] = x.groupby(O.index.floor("D")).ffill().fillna(0)
wk = M((dow >= 5))
V["long только выходные"] = one.where(wk, 0); V["long только будни"] = one.where(~wk, 0)
V["long понедельник"] = one.where(M(dow == 0), 0)
rows = {k: [*st(pnl(w), "2022", "2024"), *st(pnl(w), "2025", "2026")] + [100 * pnl(w)[str(y)].sum() for y in range(2022, 2027)] for k, w in V.items()}
T = pd.DataFrame(rows, index=["подбор год.%", "подбор Sharpe", "25-26 год.%", "25-26 Sharpe", *range(2022, 2027)]).T
print(len(T), "вариантов; Sharpe>1 на подборе:", (T["подбор Sharpe"] > 1).sum()); print(T.sort_values("подбор Sharpe", ascending=False).head(12).round(2).to_string())
pd.DataFrame({k: pnl(V[k]).resample("D").sum() for k in T.index}).to_pickle("data/research/intraday.pkl")
print("связь рангов подбора и проверки:", round(T["подбор Sharpe"].corr(T["25-26 Sharpe"], method="spearman"), 2))
