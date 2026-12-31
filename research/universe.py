"""Рыночно-нейтральные схемы на всех USDT-фьючерсах. Состав корзины на каждый день берётся
по обороту ПРОШЛЫХ 30 дней, удалённые монеты участвуют до последнего дня торгов.
Отбор вариантов: только 2022-2024."""
import json, os, urllib.request
import numpy as np, pandas as pd
D, COST = 365, .0010        # 10 б.п. с оборота: альты дороже BTC

def frames():
    k = pd.read_pickle("data/universe/k.pkl"); f = pd.read_pickle("data/universe/f.pkl")
    if os.getenv("WITH_2020"):      # добавить нетронутый период 2019-09..2021-08
        k = pd.concat([pd.read_pickle("data/universe/k0.pkl"), k], ignore_index=True)
        f = pd.concat([pd.read_pickle("data/universe/f0.pkl"), f], ignore_index=True)
    info = json.load(urllib.request.urlopen("https://fapi.binance.com/fapi/v1/exchangeInfo", timeout=30))["symbols"]
    other = {x["symbol"] for x in info if x.get("underlyingType") != "COIN"}      # акции, золото, индексы
    stable = {"USDCUSDT", "BUSDUSDT", "TUSDUSDT", "FDUSDUSDT", "USDPUSDT", "BTCDOMUSDT", "DEFIUSDT", "BTCSTUSDT"}
    k = k[~k.sym.isin(other | stable)]; k["day"] = pd.to_datetime(k.open_time, unit="ms"); k = k[k.volume > 0]
    f = f[f.sym.isin(k.sym.unique())]; f["day"] = pd.to_datetime(f.time - 1, unit="ms").dt.floor("D")
    P = lambda c: k.pivot_table(index="day", columns="sym", values=c)
    C, Q, HI = P("close"), P("quote_volume"), P("high")
    F = f.pivot_table(index="day", columns="sym", values="rate", aggfunc="sum").reindex(index=C.index, columns=C.columns).fillna(0)
    return C, Q, HI, F
C, Q, HI, F = frames(); R = C.pct_change(fill_method=None)
ADV = Q.rolling(30, min_periods=20).mean(); AGE = C.notna().cumsum(); VOL = R.rolling(30, min_periods=20).std()
RANK = ADV.where(C.notna()).rank(axis=1, ascending=False)
NET = (R - F).fillna(0)

def run(w, cost=COST):
    """w - веса на закрытии дня t; удерживаются весь день t+1. Монета исчезла: выход по последней цене."""
    w = w.where(C.notna(), 0).fillna(0); h = w.shift().fillna(0)
    return (h * NET).sum(axis=1) - w.diff().abs().sum(axis=1).shift().fillna(0) * cost

def every(w, n):
    m = np.arange(len(w)) % n == 0
    return w[m].reindex(w.index).ffill()

def basket(score, top, q=.2, n=7, inv=True):
    s = score.where((RANK <= top) & (AGE > 60)); r = s.rank(axis=1, pct=True)
    raw = (r > 1 - q).astype(float) - (r <= q).astype(float)
    if inv: raw = raw / VOL.clip(lower=.01)
    L, S = raw.clip(lower=0), -raw.clip(upper=0)
    w = L.div(L.sum(axis=1), axis=0) * .5 - S.div(S.sum(axis=1), axis=0) * .5
    return every(w.fillna(0), n)

def hedged(short, gross=.5):
    """Равновесный шорт отобранных монет против лонга BTC на ту же сумму; не больше 5% на монету."""
    w = -(short.astype(float).div(short.sum(axis=1).clip(lower=1), axis=0) * gross).clip(upper=.05)
    w["BTCUSDT"] = w["BTCUSDT"] - w.sum(axis=1); return w

def schemes():
    V, f7 = {}, F.rolling(7).mean()
    for top in (30, 80):
        for n in (7, 14, 28, 56): V[f"сильные-слабые {n}д, топ{top}"] = basket(C.pct_change(n, fill_method=None), top)
        for n in (1, 3): V[f"отскок {n}д, топ{top}"] = basket(-C.pct_change(n, fill_method=None), top, n=n)
        V[f"funding, топ{top}"] = basket(-f7, top); V[f"funding 1д, топ{top}"] = basket(-F.rolling(3).mean(), top, n=1)
        V[f"низкая волатильность, топ{top}"] = basket(-VOL, top)
        V[f"против лотерей (макс. день), топ{top}"] = basket(-R.rolling(28).max(), top)
        V[f"всплеск объёма, топ{top}"] = basket(Q.rolling(3).mean() / ADV, top); V[f"против всплеска объёма, топ{top}"] = basket(-Q.rolling(3).mean() / ADV, top)
        V[f"близость к 90д максимуму, топ{top}"] = basket(C / HI.rolling(90, min_periods=60).max(), top)
        z = lambda x: x.where(RANK <= top).rank(axis=1, pct=True)
        V[f"смесь импульс+funding+низк.волат, топ{top}"] = basket(z(C.pct_change(28, fill_method=None)) + z(-f7) + z(-VOL), top)
        alt = (RANK <= top) & (AGE > 60); alt["BTCUSDT"] = False; V[f"шорт альтов/лонг BTC, топ{top}"] = every(hedged(alt), 7)
        T = sum(np.sign(C.pct_change(n, fill_method=None)) for n in (14, 28, 56)) / 3
        x = (T / VOL).where((RANK <= top) & (AGE > 60)); V[f"тренд каждой монеты, топ{top}"] = x.div((1 / VOL).where((RANK <= top) & (AGE > 60)).sum(axis=1), axis=0)
    # Первые 20 дней нет ADV, поэтому ликвидность новичка смотрим по вчерашнему обороту.
    first = C.notna().cumsum(); real = C.columns[C.apply(pd.Series.first_valid_index) > C.index[40]]
    liquid = Q.rolling(3, min_periods=1).mean() > 5e6
    for a, b in ((2, 30), (2, 60), (7, 60), (7, 90), (30, 120)):
        s = (first >= a) & (first <= b) & liquid & C.notna(); s[[c for c in C.columns if c not in set(real)]] = False
        V[f"шорт новых листингов {a}-{b} дн./лонг BTC"] = hedged(s)
    return V

def scale(r, vol=.15):
    s = (vol / (r.rolling(60, min_periods=30).std() * D ** .5)).shift().clip(upper=3).fillna(0); return r * s

def stats(r):
    sh = lambda x: x.mean() / x.std() * D ** .5
    e = (1 + r["2022":]).cumprod()
    return {"подбор Sharpe": sh(r["2022":"2024"]), "25-26 Sharpe": sh(r["2025":"2026"]), "год.%": 100 * (e.iloc[-1] ** (D / len(e)) - 1),
            "просадка%": 100 * (1 - e / e.cummax().clip(lower=1)).max()} | {str(y): 100 * ((1 + g).prod() - 1) for y, g in r["2022":].groupby(r["2022":].index.year)}

if __name__ == "__main__":
    pd.set_option("display.width", 230); print("монет всего", C.shape[1], "период", C.index[0].date(), C.index[-1].date(), "| активных по годам", C.notna().groupby(C.index.year).mean().sum(axis=1).round().to_dict())
    V = schemes(); P = {k: scale(run(w)) for k, w in V.items()}; pd.DataFrame(P).to_pickle("data/research/universe_pnl.pkl")
    T = pd.DataFrame({k: stats(r) for k, r in P.items()}).T; T["оборот/день"] = [V[k].fillna(0).diff().abs().sum(axis=1)["2022":].mean() for k in T.index]
    print(T.sort_values("подбор Sharpe", ascending=False).round(2).to_string()); print("ранговая связь подбор/проверка", round(T["подбор Sharpe"].corr(T["25-26 Sharpe"], method="spearman"), 2))
