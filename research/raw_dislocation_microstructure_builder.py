from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from research.build_market_flow_cache import _normalize_ts_series, _read_chunks, _to_bool

BP = 1e-4
MONTH_RE = re.compile(r"-(\d{4})-(\d{2})\.zip$", re.IGNORECASE)

WINDOWS = (
    ("pre60_30", -60, -30),
    ("pre30_10", -30, -10),
    ("pre10_0", -10, 0),
    ("post0_10", 0, 10),
    ("post10_30", 10, 30),
    ("post30_60", 30, 60),
)


def build_relative_frame(spot: pd.DataFrame, futures: pd.DataFrame) -> pd.DataFrame:
    required = {"minute_start", "close_price", "imbalance", "total_notional", "trade_count"}
    for name, frame in (("spot", spot), ("futures", futures)):
        missing = required.difference(frame.columns)
        if missing:
            raise ValueError(f"{name} missing columns: {sorted(missing)}")

    keep = ["minute_start", "close_price", "imbalance", "total_notional", "trade_count"]
    s = spot[keep].rename(columns={c: f"spot_{c}" for c in keep if c != "minute_start"})
    f = futures[keep].rename(columns={c: f"fut_{c}" for c in keep if c != "minute_start"})
    x = (
        s.merge(f, on="minute_start", how="inner")
        .sort_values("minute_start")
        .drop_duplicates("minute_start", keep="last")
        .reset_index(drop=True)
    )
    x["basis_bps"] = (x["fut_close_price"] / x["spot_close_price"] - 1.0) / BP
    dt = pd.to_datetime(x["minute_start"].astype("int64"), unit="ms", utc=True)
    x["year"] = dt.dt.year.astype(int)
    return x


def detect_large_episodes(
    frame: pd.DataFrame,
    threshold_bps: float = 10.0,
    exit_bps: float = 2.0,
    max_episode_minutes: int = 240,
) -> pd.DataFrame:
    if threshold_bps <= 0:
        raise ValueError("threshold_bps must be > 0")
    if exit_bps < 0 or exit_bps >= threshold_bps:
        raise ValueError("exit_bps must satisfy 0 <= exit_bps < threshold_bps")

    rows: list[dict[str, object]] = []
    x = frame.reset_index(drop=True)
    i = 0
    while i < len(x):
        b0 = float(x.loc[i, "basis_bps"])
        if not np.isfinite(b0) or abs(b0) < threshold_bps:
            i += 1
            continue
        sign = 1 if b0 > 0 else -1
        start = i
        start_ts = int(x.loc[i, "minute_start"])
        end = i
        reason = "max_duration"
        j = i + 1
        while j < len(x):
            if int(x.loc[j, "minute_start"]) - int(x.loc[j - 1, "minute_start"]) > 60_000:
                reason = "gap"
                break
            b = float(x.loc[j, "basis_bps"])
            if not np.isfinite(b):
                reason = "nan"
                break
            if np.sign(b) != sign and abs(b) > exit_bps:
                reason = "sign_flip"
                break
            end = j
            elapsed = (int(x.loc[j, "minute_start"]) - start_ts) // 60_000
            if abs(b) <= exit_bps:
                reason = "converged"
                break
            if elapsed >= max_episode_minutes:
                reason = "max_duration"
                break
            j += 1
        rows.append({
            "start_row": start,
            "end_row": end,
            "start_ts": start_ts,
            "end_ts": int(x.loc[end, "minute_start"]),
            "year": int(x.loc[start, "year"]),
            "direction": "positive_basis" if sign > 0 else "negative_basis",
            "start_basis_bps": b0,
            "start_abs_bps": abs(b0),
            "end_basis_bps": float(x.loc[end, "basis_bps"]),
            "duration_minutes": (int(x.loc[end, "minute_start"]) - start_ts) // 60_000,
            "end_reason": reason,
        })
        i = max(end + 1, start + 1)
    return pd.DataFrame(rows)


def label_resolution(frame: pd.DataFrame, episodes: pd.DataFrame, post_minutes: int = 60) -> pd.DataFrame:
    """Label whether futures or spot contributed most to the best basis convergence."""
    rows = []
    n = len(frame)
    for _, ep in episodes.iterrows():
        s = int(ep.start_row)
        post = min(n - 1, s + post_minutes)
        b0 = float(frame.loc[s, "basis_bps"])
        sign = 1 if b0 > 0 else -1
        best = s
        best_abs = abs(b0)
        for k in range(s + 1, post + 1):
            ab = abs(float(frame.loc[k, "basis_bps"]))
            if ab < best_abs:
                best_abs = ab
                best = k

        spot0 = float(frame.loc[s, "spot_close_price"])
        fut0 = float(frame.loc[s, "fut_close_price"])
        spot_ret = float(frame.loc[best, "spot_close_price"]) / spot0 - 1.0
        fut_ret = float(frame.loc[best, "fut_close_price"]) / fut0 - 1.0
        fut_contribution = (-sign * fut_ret) / BP
        spot_contribution = (sign * spot_ret) / BP
        total = max(0.0, fut_contribution) + max(0.0, spot_contribution)
        fut_share = max(0.0, fut_contribution) / total if total > 0 else np.nan
        spot_share = max(0.0, spot_contribution) / total if total > 0 else np.nan
        if np.isfinite(fut_share) and fut_share >= 0.65:
            driver = "futures_to_spot"
        elif np.isfinite(spot_share) and spot_share >= 0.65:
            driver = "spot_to_futures"
        else:
            driver = "mixed"
        row = ep.to_dict()
        row.update({
            "best_convergence_minutes": best - s,
            "best_convergence_bps": max(0.0, abs(b0) - best_abs),
            "spot_resolution_return": spot_ret,
            "fut_resolution_return": fut_ret,
            "spot_contribution_share": spot_share,
            "fut_contribution_share": fut_share,
            "resolution_driver": driver,
        })
        rows.append(row)
    return pd.DataFrame(rows)


def month_bounds_ms(path: Path) -> tuple[int, int]:
    match = MONTH_RE.search(path.name)
    if not match:
        raise ValueError(f"cannot infer year/month from {path.name}")
    year, month = map(int, match.groups())
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    if month == 12:
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(year, month + 1, 1, tzinfo=timezone.utc)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def relevant_paths(paths: Iterable[Path], event_ts: np.ndarray, pre_s: int, post_s: int) -> list[Path]:
    if len(event_ts) == 0:
        return []
    lo = event_ts - pre_s * 1000
    hi = event_ts + post_s * 1000
    result = []
    for path in paths:
        start, end = month_bounds_ms(path)
        if np.any((lo < end) & (hi >= start)):
            result.append(path)
    return result


def _prepare_chunk(df: pd.DataFrame) -> pd.DataFrame:
    for c in ("price", "quantity", "timestamp"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["timestamp"] = _normalize_ts_series(df["timestamp"])
    df = df.dropna(subset=["price", "quantity", "timestamp"])
    df = df[(df.price > 0) & (df.quantity > 0)]
    if df.empty:
        return df
    df["timestamp"] = df["timestamp"].astype("int64")
    df["buyer_is_maker"] = _to_bool(df["buyer_is_maker"])
    df["notional"] = df["price"] * df["quantity"]
    df["buy_notional"] = np.where(~df["buyer_is_maker"], df["notional"], 0.0)
    df["sell_notional"] = np.where(df["buyer_is_maker"], df["notional"], 0.0)
    return df


def _empty_acc() -> dict[str, float | int | None]:
    return {
        "trade_count": 0,
        "total_notional": 0.0,
        "buy_notional": 0.0,
        "sell_notional": 0.0,
        "sum_trade_notional": 0.0,
        "max_trade_notional": 0.0,
        "open_ts": None,
        "open_price": None,
        "close_ts": None,
        "close_price": None,
    }


def _update_acc(acc: dict, sub: pd.DataFrame) -> None:
    if sub.empty:
        return
    acc["trade_count"] += int(len(sub))
    acc["total_notional"] += float(sub["notional"].sum())
    acc["buy_notional"] += float(sub["buy_notional"].sum())
    acc["sell_notional"] += float(sub["sell_notional"].sum())
    acc["sum_trade_notional"] += float(sub["notional"].sum())
    acc["max_trade_notional"] = max(float(acc["max_trade_notional"]), float(sub["notional"].max()))
    oi = sub["timestamp"].idxmin()
    ci = sub["timestamp"].idxmax()
    ots = int(sub.loc[oi, "timestamp"])
    cts = int(sub.loc[ci, "timestamp"])
    if acc["open_ts"] is None or ots < acc["open_ts"]:
        acc["open_ts"] = ots
        acc["open_price"] = float(sub.loc[oi, "price"])
    if acc["close_ts"] is None or cts > acc["close_ts"]:
        acc["close_ts"] = cts
        acc["close_price"] = float(sub.loc[ci, "price"])


def extract_raw_window_features(
    paths: Iterable[Path],
    events: pd.DataFrame,
    market: str,
    chunksize: int = 750_000,
) -> pd.DataFrame:
    """Read relevant raw monthly archives once and aggregate fixed event-relative windows."""
    if events.empty:
        return pd.DataFrame()
    ev = events.reset_index(drop=True).copy()
    ev["event_id"] = np.arange(len(ev), dtype=int)
    starts = ev["start_ts"].astype("int64").to_numpy()
    acc = {(int(eid), name): _empty_acc() for eid in ev.event_id for name, _, _ in WINDOWS}

    selected_paths = relevant_paths(paths, starts, 60, 60)
    for path in selected_paths:
        pstart, pend = month_bounds_ms(path)
        candidate_ids = ev.loc[
            (ev.start_ts - 60_000 < pend) & (ev.start_ts + 60_000 >= pstart), "event_id"
        ].astype(int).tolist()
        if not candidate_ids:
            continue
        for chunk in _read_chunks(path, chunksize):
            df = _prepare_chunk(chunk)
            if df.empty:
                continue
            cmin = int(df.timestamp.min())
            cmax = int(df.timestamp.max())
            for eid in candidate_ids:
                ts = int(ev.loc[eid, "start_ts"])
                if cmax < ts - 60_000 or cmin > ts + 60_000:
                    continue
                for name, a, b in WINDOWS:
                    lo = ts + a * 1000
                    hi = ts + b * 1000
                    # Half-open intervals avoid double counting boundaries.
                    sub = df[(df.timestamp >= lo) & (df.timestamp < hi)]
                    if not sub.empty:
                        _update_acc(acc[(eid, name)], sub)

    rows = []
    for eid in ev.event_id:
        row = {"event_id": int(eid), "market": market}
        for name, _, _ in WINDOWS:
            a = acc[(int(eid), name)]
            total = float(a["total_notional"])
            row[f"{name}_trade_count"] = int(a["trade_count"])
            row[f"{name}_total_notional"] = total
            row[f"{name}_imbalance"] = (
                (float(a["buy_notional"]) - float(a["sell_notional"])) / total if total > 0 else np.nan
            )
            row[f"{name}_mean_trade_notional"] = (
                float(a["sum_trade_notional"]) / int(a["trade_count"]) if int(a["trade_count"]) > 0 else np.nan
            )
            row[f"{name}_max_trade_notional"] = float(a["max_trade_notional"]) if int(a["trade_count"]) > 0 else np.nan
            op = a["open_price"]
            cp = a["close_price"]
            row[f"{name}_price_return"] = (float(cp) / float(op) - 1.0) if op and cp else np.nan
        rows.append(row)
    return pd.DataFrame(rows)


def combine_market_features(events: pd.DataFrame, spot: pd.DataFrame, futures: pd.DataFrame) -> pd.DataFrame:
    x = events.reset_index(drop=True).copy()
    x["event_id"] = np.arange(len(x), dtype=int)
    spot_w = spot.drop(columns=["market"], errors="ignore").add_prefix("spot_").rename(columns={"spot_event_id": "event_id"})
    fut_w = futures.drop(columns=["market"], errors="ignore").add_prefix("fut_").rename(columns={"fut_event_id": "event_id"})
    x = x.merge(spot_w, on="event_id", how="left").merge(fut_w, on="event_id", how="left")

    for name, _, _ in WINDOWS:
        si = f"spot_{name}_imbalance"
        fi = f"fut_{name}_imbalance"
        if si in x and fi in x:
            x[f"{name}_flow_gap"] = x[fi] - x[si]
        sr = f"spot_{name}_price_return"
        fr = f"fut_{name}_price_return"
        if sr in x and fr in x:
            x[f"{name}_return_gap_bps"] = (x[fr] - x[sr]) / BP

    if "fut_pre10_0_imbalance" in x and "fut_post0_10_imbalance" in x:
        x["fut_flow_reversal_10s"] = x["fut_post0_10_imbalance"] - x["fut_pre10_0_imbalance"]
    if "spot_pre10_0_imbalance" in x and "spot_post0_10_imbalance" in x:
        x["spot_flow_reversal_10s"] = x["spot_post0_10_imbalance"] - x["spot_pre10_0_imbalance"]
    return x


def summarize_labels(events: pd.DataFrame, min_sample: int = 5) -> pd.DataFrame:
    if events.empty:
        return pd.DataFrame()
    numeric = [
        c for c in events.columns
        if c.startswith(("spot_", "fut_", "pre", "post")) and pd.api.types.is_numeric_dtype(events[c])
    ]
    rows = []
    for (symbol, driver), g in events.groupby(["symbol", "resolution_driver"]):
        if len(g) < min_sample:
            continue
        row = {"symbol": symbol, "resolution_driver": driver, "count": int(len(g))}
        for c in numeric:
            row[f"median_{c}"] = float(g[c].median()) if g[c].notna().any() else np.nan
        rows.append(row)
    return pd.DataFrame(rows)


def add_predictability_windows(events: pd.DataFrame) -> pd.DataFrame:
    """Normalize expected V132.5 column names if older aliases are present."""
    result = events.copy()
    alias_pairs = {
        "spot_imbalance_m60_m30": "spot_imbalance_-60_-30",
        "fut_imbalance_m60_m30": "fut_imbalance_-60_-30",
        "spot_imbalance_m30_m10": "spot_imbalance_-30_-10",
        "fut_imbalance_m30_m10": "fut_imbalance_-30_-10",
        "spot_imbalance_m10_0": "spot_imbalance_-10_0",
        "fut_imbalance_m10_0": "fut_imbalance_-10_0",
        "spot_return_m10_0": "spot_return_-10_0",
        "fut_return_m10_0": "fut_return_-10_0",
        "spot_notional_m10_0": "spot_notional_-10_0",
        "fut_notional_m10_0": "fut_notional_-10_0",
    }
    for dst, src in alias_pairs.items():
        if dst not in result.columns and src in result.columns:
            result[dst] = result[src]
    return result
