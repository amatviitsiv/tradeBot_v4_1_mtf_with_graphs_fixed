"""Тренд + корзина (прошли 2020-2021) + спот/фьючерс BTC на половину капитала. 2020-06..2026-11."""
import research.pre2022 as H          # включает данные 2020-2021
import numpy as np, pandas as pd
import research.universe as U
A, Z = "2020-06-01", "2026-11-30"
W = {k: w for k, w in U.schemes().items() if "тренд каждой" in k or "смесь" in k}

def parts(cost=.0010, lag=0):
    P = {k: U.scale(U.run(w.shift(lag), cost)) for k, w in W.items()}; m = lambda s: sum(v for k, v in P.items() if s in k) / 2
    return m("тренд каждой"), m("смесь")

def full(r):
    r = r[A:Z]; e = (1 + r).cumprod(); u = e < e.cummax(); g = (~u).cumsum()[u]; mo = r.resample("ME").sum()
    return {"год.%": 100 * (e.iloc[-1] ** (365 / len(e)) - 1), "просадка%": 100 * (1 - e / e.cummax().clip(lower=1)).max(), "Sharpe": r.mean() / r.std() * 365 ** .5,
            "дней без макс.": g.value_counts().max(), "месяцев+%": 100 * (mo > 0).mean()} | {str(y): 100 * ((1 + x).prod() - 1) for y, x in r.groupby(r.index.year)}

if __name__ == "__main__":
    pd.set_option("display.width", 230); t3 = H.trend3(); tr, b = parts(); T = (tr + t3) / 2
    carry = .5 * U.F["BTCUSDT"] / 1.5      # половина капитала; без базиса и разовых комиссий входа
    two = lambda v, x=T, y=b: U.scale((x + y) / 2, v)
    tr2, b2 = parts(.0020); trl, bl = parts(lag=1)
    R = {"тренд (все варианты)": U.scale(T, .12), "корзина": U.scale(b, .12), "спот+фьючерс BTC, 50% капитала": carry, "тренд+корзина": two(.12), "ВСЁ ВМЕСТЕ": two(.12) + carry,
         "всё, риск вдвое ниже": two(.06) + carry, "всё, издержки x2": two(.12, (tr2 + H.trend3(.0014)) / 2, b2) + carry, "всё, вход на день позже": two(.12, (trl + H.trend3(lag=1)) / 2, bl) + carry}
    print(pd.DataFrame({k: full(v) for k, v in R.items()}).T.round(1).to_string())
    x = R["ВСЁ ВМЕСТЕ"][A:Z]; q = x.resample("QE").sum(); print("кварталов в плюсе", (q > 0).sum(), "из", len(q), "худший", round(100 * q.min(), 1)); y12 = x.rolling(365).sum().dropna(); print("худшие 12 месяцев %", round(100 * y12.min(), 1), "доля 12-мес. окон в плюсе", round(100 * (y12 > 0).mean()))
    rng = np.random.default_rng(0); v = x.to_numpy(); n = len(v); s = []
    for _ in range(4000):        # блоки по 20 дней, год торговли
        i = rng.integers(0, n - 20, 19); s.append(np.prod(1 + np.concatenate([v[a:a + 20] for a in i])[:365]) - 1)
    print("случайный год, перцентили 5/25/50/75/95:", np.percentile(s, [5, 25, 50, 75, 95]).round(3).tolist(), "вероятность убыточного года", round(float(np.mean(np.array(s) < 0)), 2))
