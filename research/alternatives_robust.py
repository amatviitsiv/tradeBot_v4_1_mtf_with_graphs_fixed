"""Прочность двух выживших схем: медленный тренд и продажа волатильности BTC."""
import itertools
import numpy as np, pandas as pd
import research.alternatives as A
from research.alternatives import B3, C, D, SYMS, VOL, F, R, pnl, stat, straddle, target, trend

def tr(cols, hor, lo=False, vol=.15, lag=0, cost=A.COST):
    s = sum(np.sign(C[cols].pct_change(n)) for n in hor) / len(hor)
    if lo: s = s.clip(lower=0)
    return pnl(target((s / VOL[cols] / len(cols)).shift(lag), vol), cost)

def episodes(cols, hor=(14, 28, 56)):
    """Сделка = непрерывный отрезок с одним знаком позиции по монете."""
    s = sum(np.sign(C[cols].pct_change(n)) for n in hor) / 3; out = []
    for c in cols:
        x = np.sign(s[c]["2022":]); r = (x.shift() * (R[c] - F[c]))["2022":]
        g = (x != x.shift()).cumsum().shift()
        q = r.groupby(g).agg(["sum", "size"]); q = q[q["sum"] != 0]; q["sum"] -= 2 * A.COST; out.append(q)
    return pd.concat(out)

if __name__ == "__main__":
    pd.set_option("display.width", 220)
    H = {"база 14/28/56": (14, 28, 56), "7/14/28": (7, 14, 28), "28/56/84": (28, 56, 84), "10/20/40": (10, 20, 40), "только 7": (7,), "только 14": (14,), "только 28": (28,), "только 56": (56,), "только 84": (84,)}
    for nm, cols in {"10 монет": SYMS, "BTC+ETH+SOL": B3, "BTC+ETH": B3[:2]}.items():
        rows = {k: stat(tr(cols, h)) for k, h in H.items()}
        rows["база, вход на день позже"] = stat(tr(cols, H["база 14/28/56"], lag=1)); rows["база, издержки x3"] = stat(tr(cols, H["база 14/28/56"], cost=.0021))
        print("\nТренд long/short:", nm); print(pd.DataFrame(rows).T.round(2).to_string())
        e = episodes(cols); w, l = e["sum"][e["sum"] > 0], -e["sum"][e["sum"] <= 0]
        print(f"сделок {len(e)} винрейт {100*len(w)/len(e):.0f}% средняя прибыль/убыток {w.mean()/l.mean():.1f} дней в сделке {e['size'].median():.0f}; серия убытков макс {max((len(list(g)) for k, g in itertools.groupby(e['sum']<=0) if k), default=0)}")
        base = trend(cols); rng = np.random.default_rng(1); z = []
        for _ in range(300):
            k = int(rng.integers(90, len(C) - 90)); w0 = pd.DataFrame(np.roll(base.fillna(0).to_numpy(), k, axis=0), C.index, base.columns)
            z.append(stat(pnl(target(w0)))["Sharpe"])
        b = stat(tr(cols, H["база 14/28/56"]))["Sharpe"]; print(f"случайные сдвиги: Sharpe медиана {np.median(z):.2f}, 95% {np.quantile(z,.95):.2f}; наш {b:.2f}, лучше {100*np.mean(np.array(z)<b):.0f}% случайных")
    iv = {c: A.dvol(c) for c in ("BTC", "ETH")}; A.dvol = lambda c: iv[c]
    for cur in ("BTC", "ETH"):
        for sp in (.02, .05):
            rs = [straddle(f"{cur}USDT", cur, sp, off) for off in range(0, 30, 3)]
            t = pd.DataFrame([stat(r) for r in rs]); m = stat(sum(rs) / len(rs))
            print(f"\nПродажа волатильности {cur}, потеря {sp:.0%} волат.: год.% по 10 датам старта", t["год.%"].round(1).tolist(), "\n  10 траншей вместе:", {k: round(float(v), 2) for k, v in m.items()})
            if cur == "BTC" and sp == .02: vs = sum(rs) / len(rs)
    T = tr(SYMS, H["база 14/28/56"]); T3 = tr(B3, H["база 14/28/56"])
    print("\nПортфели"); print(pd.DataFrame({"тренд BTC+ETH+SOL": stat(T3), "тренд 10": stat(T), "тренд10 + волат. BTC (по 100%)": stat(T + vs), "50/50": stat((T + vs) / 2)}).T.round(2).to_string())
    print("худший день: тренд", T.min().round(3), "волат.", vs.min().round(3), "худший месяц волат.", vs.resample("30D").sum().min().round(3))
