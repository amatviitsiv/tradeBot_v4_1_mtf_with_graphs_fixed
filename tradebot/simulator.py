"""Исполнение сделок на 5m свечах: вход по следующему открытию, SL/TP/таймаут.

Если SL и TP задеты в одной 5m свече, считается, что сработал SL.
Гэп через стоп исполняется по открытию свечи, то есть хуже стопа.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

TAKER = 0.0005      # комиссия taker Binance USDT-M, VIP0
MAKER = 0.0002      # TP стоит лимитным ордером
SLIPPAGE = 0.0002   # на каждое рыночное исполнение
BAR_MS = 300_000


@dataclass(frozen=True)
class Exit:
    tp: float       # в ATR(24h, 1h свечи)
    sl: float
    hours: int      # предельное время в позиции


def outcomes(m5: pd.DataFrame, funding: pd.DataFrame, entry_ms: np.ndarray, side: np.ndarray,
             atr: np.ndarray, ex: Exit, chunk: int = 4000) -> pd.DataFrame:
    """Чистый результат каждой сделки (доля от номинала), независимо друг от друга."""
    t0, bars = int(m5["open_time"].iloc[0]), ex.hours * 12
    o, h, l = (m5[c].to_numpy(float) for c in ("open", "high", "low"))
    pos = (entry_ms - t0) // BAR_MS
    ftime = funding["time"].to_numpy()
    fcum = np.concatenate([[0.0], np.cumsum(funding["rate"].to_numpy())])
    n = len(pos)
    net, reason = np.full(n, np.nan), np.full(n, "", dtype="U4")
    exit_ms, entry_px, exit_px = np.zeros(n, "int64"), np.full(n, np.nan), np.full(n, np.nan)
    ok = np.flatnonzero((pos >= 0) & (pos + bars < len(o)) & np.isfinite(atr))
    for start in range(0, len(ok), chunk):
        k = ok[start:start + chunk]
        p, s, a = pos[k], side[k], atr[k]
        idx = p[:, None] + np.arange(bars)
        px = o[p]
        tp_px, sl_px = px + s * ex.tp * a, px - s * ex.sl * a
        long = (s > 0)[:, None]
        hi, lo = h[idx], l[idx]
        hit_sl = np.where(long, lo <= sl_px[:, None], hi >= sl_px[:, None])
        hit_tp = np.where(long, hi > tp_px[:, None], lo < tp_px[:, None])
        first_sl = np.where(hit_sl.any(1), hit_sl.argmax(1), bars)
        first_tp = np.where(hit_tp.any(1), hit_tp.argmax(1), bars)
        is_sl = (first_sl <= first_tp) & (first_sl < bars)
        is_tp = ~is_sl & (first_tp < bars)
        j = np.minimum(first_sl, first_tp)
        gap = o[p + j]
        out = np.where(is_sl, np.where(s > 0, np.minimum(sl_px, gap), np.maximum(sl_px, gap)),
                       np.where(is_tp, tp_px, gap))
        cost = TAKER + SLIPPAGE + np.where(is_tp, MAKER, TAKER + SLIPPAGE)
        end = t0 + (p + j) * BAR_MS
        paid = (fcum[np.searchsorted(ftime, end, "right")]
                - fcum[np.searchsorted(ftime, entry_ms[k], "right")])
        net[k] = s * (out / px - 1) - cost - s * paid
        reason[k] = np.where(is_sl, "SL", np.where(is_tp, "TP", "TIME"))
        exit_ms[k], entry_px[k], exit_px[k] = end + BAR_MS, px, out
    return pd.DataFrame({"entry_ms": entry_ms, "exit_ms": exit_ms, "side": side, "atr": atr,
                         "entry": entry_px, "exit": exit_px, "net": net, "reason": reason})


def limit_outcomes(m5: pd.DataFrame, funding: pd.DataFrame, placed_ms: np.ndarray, side: np.ndarray,
                   limit: np.ndarray, atr: np.ndarray, ex: Exit, wait_bars: int) -> pd.DataFrame:
    """Вход лимитным ордером, который живёт wait_bars свечей. Допущения против нас:
    исполнение только если цена прошла СКВОЗЬ лимит; в свече входа TP не засчитывается, а SL да.
    Если рынок уже лучше лимита при постановке (post-only отклонён), сделки нет.
    """
    t0, bars = int(m5["open_time"].iloc[0]), ex.hours * 12
    o, h, l = (m5[c].to_numpy(float) for c in ("open", "high", "low"))
    ftime = funding["time"].to_numpy()
    fcum = np.concatenate([[0.0], np.cumsum(funding["rate"].to_numpy())])
    rows = []
    for i, start in enumerate((placed_ms - t0) // BAR_MS):
        s, px, a = int(side[i]), float(limit[i]), float(atr[i])
        if s == 0 or start < 0 or start + wait_bars + bars >= len(o) or not np.isfinite(a + px):
            continue
        if s * (o[start] - px) < 0:
            continue
        through = (l[start:start + wait_bars] < px) if s > 0 else (h[start:start + wait_bars] > px)
        if not through.any():
            continue
        k = start + int(through.argmax())
        tp, sl = px + s * ex.tp * a, px - s * ex.sl * a
        hi, lo = h[k:k + bars], l[k:k + bars]
        hit_sl = lo <= sl if s > 0 else hi >= sl
        hit_tp = hi > tp if s > 0 else lo < tp
        hit_tp[0] = False
        j_sl = int(hit_sl.argmax()) if hit_sl.any() else bars
        j_tp = int(hit_tp.argmax()) if hit_tp.any() else bars
        j = min(j_sl, j_tp)
        if j_sl <= j_tp and j_sl < bars:
            reason = "SL"
            out = sl if j == 0 else (min(sl, o[k + j]) if s > 0 else max(sl, o[k + j]))
        elif j_tp < bars:
            reason, out = "TP", tp
        else:
            reason, out = "TIME", o[k + bars]
        entry_ms, end = t0 + k * BAR_MS, t0 + (k + j) * BAR_MS
        paid = fcum[np.searchsorted(ftime, end, "right")] - fcum[np.searchsorted(ftime, entry_ms, "right")]
        cost = MAKER + (MAKER if reason == "TP" else TAKER + SLIPPAGE)
        rows.append((i, entry_ms, end + BAR_MS, s, a, px, out, s * (out / px - 1) - cost - s * paid, reason))
    return pd.DataFrame(rows, columns=["row", "entry_ms", "exit_ms", "side", "atr", "entry", "exit",
                                       "net", "reason"])


def no_overlap(entry_ms: np.ndarray, exit_ms: np.ndarray) -> np.ndarray:
    """Одна позиция на монету: пропускаем сигналы, пока открыта предыдущая."""
    keep, free_at = np.zeros(len(entry_ms), bool), -1
    for i in range(len(entry_ms)):
        if entry_ms[i] >= free_at:
            keep[i], free_at = True, exit_ms[i]
    return keep
