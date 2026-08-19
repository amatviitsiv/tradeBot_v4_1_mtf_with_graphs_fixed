from __future__ import annotations
from pathlib import Path
import numpy as np
import pandas as pd
from aggtrade_stream import iter_aggtrades

BP=1e-4

def aggregate_seconds(path: Path, bucket_seconds: int=5) -> pd.DataFrame:
    """Stream raw aggTrades into compact fixed-time flow bars."""
    bucket_ms=int(bucket_seconds)*1000
    rows=[]; cur=None; buy_qty=sell_qty=qty=notional=0.0; first=last=hi=lo=np.nan; trades=0
    for tr in iter_aggtrades(path, skip_invalid_rows=True):
        b=(int(tr.timestamp)//bucket_ms)*bucket_ms
        if cur is not None and b!=cur:
            rows.append((cur,first,last,hi,lo,qty,buy_qty,sell_qty,notional,trades))
            buy_qty=sell_qty=qty=notional=0.0; first=last=hi=lo=np.nan; trades=0
        cur=b; px=float(tr.price); q=float(tr.quantity)
        if trades==0: first=hi=lo=px
        last=px; hi=max(hi,px); lo=min(lo,px); qty+=q; notional+=px*q; trades+=1
        # Binance m=true => buyer is maker => aggressive seller.
        if bool(tr.buyer_is_maker): sell_qty+=q
        else: buy_qty+=q
    if cur is not None:
        rows.append((cur,first,last,hi,lo,qty,buy_qty,sell_qty,notional,trades))
    x=pd.DataFrame(rows,columns=["ts","open","close","high","low","qty","buy_qty","sell_qty","notional","trades"])
    if x.empty: return x
    x["imbalance"]=(x.buy_qty-x.sell_qty)/(x.qty.replace(0,np.nan))
    x["ret"]=x.close.pct_change()
    x["range_bps"]=(x.high/x.low-1.0)/BP
    return x

def merge_markets(spot: pd.DataFrame, fut: pd.DataFrame) -> pd.DataFrame:
    s=spot[["ts","close","imbalance","notional","trades","range_bps"]].rename(columns={
        "close":"spot_close","imbalance":"spot_imb","notional":"spot_notional","trades":"spot_trades","range_bps":"spot_range_bps"})
    f=fut[["ts","close","imbalance","notional","trades","range_bps"]].rename(columns={
        "close":"fut_close","imbalance":"fut_imb","notional":"fut_notional","trades":"fut_trades","range_bps":"fut_range_bps"})
    x=s.merge(f,on="ts",how="inner").sort_values("ts").reset_index(drop=True)
    x["basis_bps"]=(x.fut_close/x.spot_close-1.0)/BP
    x["flow_divergence"]=x.fut_imb-x.spot_imb
    x["joint_imbalance"]=(x.fut_imb+x.spot_imb)/2.0
    x["fut_ret_1"]=x.fut_close.pct_change()
    return x

def add_features(x: pd.DataFrame, rolling_buckets: int=120) -> pd.DataFrame:
    z=x.copy()
    for c in ["flow_divergence","joint_imbalance","basis_bps","fut_notional","spot_notional"]:
        m=z[c].rolling(rolling_buckets,min_periods=max(20,rolling_buckets//4)).mean()
        sd=z[c].rolling(rolling_buckets,min_periods=max(20,rolling_buckets//4)).std().replace(0,np.nan)
        z[c+"_z"]=(z[c]-m)/sd
    return z

def event_candidates(x: pd.DataFrame, z_threshold: float=2.0, cooldown_buckets: int=12) -> pd.DataFrame:
    """Candidate families are descriptive, not directional strategy rules."""
    rows=[]; last={}
    specs=[
        ("flow_divergence","flow_divergence_z"),
        ("joint_pressure","joint_imbalance_z"),
        ("basis_shock","basis_bps_z"),
    ]
    for i,r in x.iterrows():
        for family,col in specs:
            v=float(r[col]) if pd.notna(r[col]) else np.nan
            if not np.isfinite(v) or abs(v)<z_threshold: continue
            key=(family,1 if v>0 else -1)
            if i-last.get(key,-10**9)<cooldown_buckets: continue
            last[key]=i
            rows.append({"row_index":int(i),"ts":int(r.ts),"family":family,
                         "direction":"positive" if v>0 else "negative","feature_z":v,
                         "basis_bps":float(r.basis_bps),"flow_divergence":float(r.flow_divergence),
                         "joint_imbalance":float(r.joint_imbalance)})
    return pd.DataFrame(rows)

def forward_reactions(x: pd.DataFrame, events: pd.DataFrame, bucket_seconds: int, horizons_seconds=(5,15,30,60,300)) -> pd.DataFrame:
    rows=[]
    for _,e in events.iterrows():
        i=int(e.row_index); base=float(x.loc[i,"fut_close"]); rec=e.to_dict()
        for h in horizons_seconds:
            steps=max(1,int(round(h/bucket_seconds))); k=i+steps
            rec[f"return_{h}s"]=np.nan if k>=len(x) else float(x.loc[k,"fut_close"]/base-1.0)
            rec[f"basis_change_{h}s_bps"]=np.nan if k>=len(x) else float(x.loc[k,"basis_bps"]-x.loc[i,"basis_bps"])
        rows.append(rec)
    return pd.DataFrame(rows)

def summarize(events: pd.DataFrame, horizons_seconds=(5,15,30,60,300), min_sample=20) -> pd.DataFrame:
    if events.empty: return pd.DataFrame()
    rows=[]
    for (symbol,year,family,direction),g in events.groupby(["symbol","year","family","direction"]):
        if len(g)<min_sample: continue
        for h in horizons_seconds:
            r=g[f"return_{h}s"].dropna()
            if len(r)<min_sample: continue
            sign=1 if direction=="positive" else -1
            aligned=r*sign
            rows.append({"symbol":symbol,"year":int(year),"family":family,"direction":direction,
                         "horizon_seconds":int(h),"count":int(len(r)),
                         "mean_return_bps":float(r.mean()/BP),"median_return_bps":float(r.median()/BP),
                         "aligned_mean_bps":float(aligned.mean()/BP),
                         "aligned_positive_rate":float((aligned>0).mean()),
                         "median_abs_return_bps":float(r.abs().median()/BP)})
    return pd.DataFrame(rows)

def _z_bucket(abs_z: float) -> str:
    if abs_z < 2.5:
        return "2.0-2.5"
    if abs_z < 3.0:
        return "2.5-3.0"
    if abs_z < 4.0:
        return "3.0-4.0"
    if abs_z < 5.0:
        return "4.0-5.0"
    return "5.0+"


def _basis_context(basis_z: float, threshold: float = 2.0) -> str:
    if not np.isfinite(basis_z):
        return "unknown"
    if basis_z >= threshold:
        return "positive_extreme"
    if basis_z <= -threshold:
        return "negative_extreme"
    return "normal"


def joint_pressure_events(
    x: pd.DataFrame,
    min_abs_z: float = 2.0,
    cooldown_buckets: int = 12,
    basis_context_z: float = 2.0,
) -> pd.DataFrame:
    rows = []
    last = {}
    for i, r in x.iterrows():
        z = float(r["joint_imbalance_z"]) if pd.notna(r["joint_imbalance_z"]) else np.nan
        if not np.isfinite(z) or abs(z) < min_abs_z:
            continue
        direction = "positive" if z > 0 else "negative"
        if i - last.get(direction, -10**9) < cooldown_buckets:
            continue
        last[direction] = i
        bz = float(r["basis_bps_z"]) if pd.notna(r["basis_bps_z"]) else np.nan
        rows.append({
            "row_index": int(i),
            "ts": int(r["ts"]),
            "direction": direction,
            "joint_pressure_z": z,
            "abs_joint_pressure_z": abs(z),
            "z_bucket": _z_bucket(abs(z)),
            "basis_bps": float(r["basis_bps"]),
            "basis_z": bz,
            "basis_context": _basis_context(bz, basis_context_z),
            "joint_imbalance": float(r["joint_imbalance"]),
        })
    return pd.DataFrame(rows)


def add_joint_pressure_reactions(
    x: pd.DataFrame,
    events: pd.DataFrame,
    bucket_seconds: int,
    horizons_seconds=(5,15,30,60,300),
) -> pd.DataFrame:
    rows = []
    for _, e in events.iterrows():
        i = int(e["row_index"])
        base = float(x.loc[i, "fut_close"])
        rec = e.to_dict()
        sign = 1.0 if e["direction"] == "positive" else -1.0
        for h in horizons_seconds:
            steps = max(1, int(round(h / bucket_seconds)))
            k = i + steps
            if k >= len(x):
                rec[f"return_{h}s"] = np.nan
                rec[f"aligned_return_{h}s"] = np.nan
            else:
                ret = float(x.loc[k, "fut_close"] / base - 1.0)
                rec[f"return_{h}s"] = ret
                rec[f"aligned_return_{h}s"] = ret * sign
        rows.append(rec)
    return pd.DataFrame(rows)


def summarize_joint_pressure(
    events: pd.DataFrame,
    horizons_seconds=(5,15,30,60,300),
    min_sample: int = 20,
) -> pd.DataFrame:
    if events.empty:
        return pd.DataFrame()
    rows = []
    group_cols = ["symbol","year","direction","z_bucket","basis_context"]
    for keys, g in events.groupby(group_cols):
        if len(g) < min_sample:
            continue
        symbol, year, direction, z_bucket, basis_context = keys
        for h in horizons_seconds:
            vals = g[f"aligned_return_{h}s"].dropna()
            if len(vals) < min_sample:
                continue
            pos = vals[vals > 0].sum()
            neg = -vals[vals < 0].sum()
            pf = float(pos / neg) if neg > 0 else float("inf")
            rows.append({
                "symbol": symbol,
                "year": int(year),
                "direction": direction,
                "z_bucket": z_bucket,
                "basis_context": basis_context,
                "horizon_seconds": int(h),
                "count": int(len(vals)),
                "mean_aligned_bps": float(vals.mean() / BP),
                "median_aligned_bps": float(vals.median() / BP),
                "positive_rate": float((vals > 0).mean()),
                "profit_factor": pf,
            })
    return pd.DataFrame(rows)


FIXED_RULES = {
    "moderate_pressure_normal_basis": {
        "description": "2.0 <= |joint_pressure_z| < 3.0 and normal basis context",
    },
    "negative_pressure_positive_basis": {
        "description": "joint_pressure_z <= -2.0 and positive extreme basis",
    },
    "positive_pressure_negative_basis": {
        "description": "joint_pressure_z >= 2.0 and negative extreme basis",
    },
}


def classify_fixed_rule(row) -> str | None:
    z = float(row["joint_pressure_z"])
    context = str(row["basis_context"])

    if 2.0 <= abs(z) < 3.0 and context == "normal":
        return "moderate_pressure_normal_basis"
    if z <= -2.0 and context == "positive_extreme":
        return "negative_pressure_positive_basis"
    if z >= 2.0 and context == "negative_extreme":
        return "positive_pressure_negative_basis"
    return None


def fixed_rule_events(events: pd.DataFrame) -> pd.DataFrame:
    if events.empty:
        return events.copy()
    out = events.copy()
    out["rule"] = [classify_fixed_rule(row) for _, row in out.iterrows()]
    return out[out["rule"].notna()].copy()


def validate_fixed_rules(
    events: pd.DataFrame,
    horizons_seconds=(30, 60, 300),
    costs_bps=(0, 2, 5, 10),
    min_sample: int = 20,
) -> pd.DataFrame:
    if events.empty:
        return pd.DataFrame()

    rows = []
    for symbol, sf in events.groupby("symbol"):
        years = sorted(int(y) for y in sf["year"].unique())
        for test_year in [y for y in years if y >= 2023]:
            train_years = [y for y in years if y < test_year]
            test = sf[sf["year"] == test_year]

            for rule, rg in test.groupby("rule"):
                if len(rg) < min_sample:
                    continue

                for h in horizons_seconds:
                    col = f"aligned_return_{h}s"
                    if col not in rg.columns:
                        continue
                    vals = rg[col].dropna()
                    if len(vals) < min_sample:
                        continue

                    for cost in costs_bps:
                        net = vals / BP - float(cost)
                        pos = net[net > 0].sum()
                        neg = -net[net < 0].sum()
                        pf = float(pos / neg) if neg > 0 else float("inf")

                        rows.append({
                            "symbol": symbol,
                            "rule": rule,
                            "train_years": ";".join(map(str, train_years)),
                            "test_year": int(test_year),
                            "horizon_seconds": int(h),
                            "cost_bps": float(cost),
                            "count": int(len(vals)),
                            "mean_gross_bps": float((vals / BP).mean()),
                            "median_gross_bps": float((vals / BP).median()),
                            "mean_net_bps": float(net.mean()),
                            "median_net_bps": float(net.median()),
                            "positive_rate": float((net > 0).mean()),
                            "profit_factor": pf,
                        })
    return pd.DataFrame(rows)


def yearly_fixed_rule_summary(
    events: pd.DataFrame,
    horizons_seconds=(30, 60, 300),
    min_sample: int = 20,
) -> pd.DataFrame:
    if events.empty:
        return pd.DataFrame()

    rows = []
    for (symbol, year, rule), g in events.groupby(["symbol", "year", "rule"]):
        if len(g) < min_sample:
            continue
        for h in horizons_seconds:
            col = f"aligned_return_{h}s"
            vals = g[col].dropna()
            if len(vals) < min_sample:
                continue
            pos = vals[vals > 0].sum()
            neg = -vals[vals < 0].sum()
            pf = float(pos / neg) if neg > 0 else float("inf")
            rows.append({
                "symbol": symbol,
                "year": int(year),
                "rule": rule,
                "horizon_seconds": int(h),
                "count": int(len(vals)),
                "mean_gross_bps": float((vals / BP).mean()),
                "median_gross_bps": float((vals / BP).median()),
                "positive_rate": float((vals > 0).mean()),
                "profit_factor": pf,
            })
    return pd.DataFrame(rows)


def eth_basis_confirmed_events(events: pd.DataFrame) -> pd.DataFrame:
    """Keep only the two mirrored ETH rules selected after V132.11."""
    if events.empty:
        return events.copy()
    out = events.copy()
    out = out[out["symbol"] == "ETHUSDT"].copy()
    allowed = {
        "negative_pressure_positive_basis",
        "positive_pressure_negative_basis",
    }
    return out[out["rule"].isin(allowed)].copy()


def add_execution_path_metrics(
    x: pd.DataFrame,
    events: pd.DataFrame,
    bucket_seconds: int = 5,
    entry_delays_seconds=(0, 1, 2, 5),
    exits_seconds=(30, 60, 120, 300),
) -> pd.DataFrame:
    """Add delayed-entry return, MFE and MAE for fixed directional ETH rules.

    Rules:
      negative_pressure_positive_basis -> SHORT futures
      positive_pressure_negative_basis -> LONG futures

    Delay is rounded up to the next available 5s bucket when needed.
    """
    if events.empty:
        return events.copy()

    rows = []
    for _, e in events.iterrows():
        i = int(e["row_index"])
        rule = str(e["rule"])
        side = -1.0 if rule == "negative_pressure_positive_basis" else 1.0
        rec = e.to_dict()

        for delay in entry_delays_seconds:
            delay_steps = int(np.ceil(float(delay) / float(bucket_seconds)))
            entry_i = i + delay_steps
            if entry_i >= len(x):
                for exit_s in exits_seconds:
                    rec[f"netpath_d{delay}s_x{exit_s}s_return"] = np.nan
                    rec[f"mfe_d{delay}s_x{exit_s}s_return"] = np.nan
                    rec[f"mae_d{delay}s_x{exit_s}s_return"] = np.nan
                continue

            entry_price = float(x.loc[entry_i, "fut_close"])

            for exit_s in exits_seconds:
                hold_steps = max(1, int(np.ceil(float(exit_s) / float(bucket_seconds))))
                end_i = min(entry_i + hold_steps, len(x) - 1)

                exit_price = float(x.loc[end_i, "fut_close"])
                gross = (exit_price / entry_price - 1.0) * side

                path_prices = x.loc[entry_i:end_i, "fut_close"].astype(float).to_numpy()
                path_returns = (path_prices / entry_price - 1.0) * side
                mfe = float(np.nanmax(path_returns)) if len(path_returns) else np.nan
                mae = float(np.nanmin(path_returns)) if len(path_returns) else np.nan

                rec[f"netpath_d{delay}s_x{exit_s}s_return"] = gross
                rec[f"mfe_d{delay}s_x{exit_s}s_return"] = mfe
                rec[f"mae_d{delay}s_x{exit_s}s_return"] = mae

        rows.append(rec)

    return pd.DataFrame(rows)


def summarize_eth_execution(
    events: pd.DataFrame,
    entry_delays_seconds=(0, 1, 2, 5),
    exits_seconds=(30, 60, 120, 300),
    costs_bps=(2, 5, 10),
    slippage_bps=(0, 1, 2),
    min_sample: int = 20,
) -> pd.DataFrame:
    if events.empty:
        return pd.DataFrame()

    rows = []
    for (year, rule), g in events.groupby(["year", "rule"]):
        if len(g) < min_sample:
            continue

        for delay in entry_delays_seconds:
            for exit_s in exits_seconds:
                ret_col = f"netpath_d{delay}s_x{exit_s}s_return"
                mfe_col = f"mfe_d{delay}s_x{exit_s}s_return"
                mae_col = f"mae_d{delay}s_x{exit_s}s_return"

                gross = g[ret_col].dropna()
                if len(gross) < min_sample:
                    continue

                mfe = g.loc[gross.index, mfe_col].astype(float)
                mae = g.loc[gross.index, mae_col].astype(float)

                gross_bps = gross / BP
                for cost in costs_bps:
                    for slip in slippage_bps:
                        total_friction = float(cost) + float(slip)
                        net = gross_bps - total_friction
                        pos = net[net > 0].sum()
                        neg = -net[net < 0].sum()
                        pf = float(pos / neg) if neg > 0 else float("inf")

                        rows.append({
                            "symbol": "ETHUSDT",
                            "year": int(year),
                            "rule": rule,
                            "entry_delay_seconds": int(delay),
                            "exit_seconds": int(exit_s),
                            "cost_bps": float(cost),
                            "slippage_bps": float(slip),
                            "count": int(len(net)),
                            "mean_gross_bps": float(gross_bps.mean()),
                            "median_gross_bps": float(gross_bps.median()),
                            "mean_net_bps": float(net.mean()),
                            "median_net_bps": float(net.median()),
                            "positive_rate": float((net > 0).mean()),
                            "profit_factor": pf,
                            "median_mfe_bps": float((mfe / BP).median()),
                            "median_mae_bps": float((mae / BP).median()),
                        })

    return pd.DataFrame(rows)


def add_causal_signal_metrics(
    x: pd.DataFrame,
    events: pd.DataFrame,
    bucket_seconds: int = 5,
    horizons_seconds=(5, 15, 30, 60, 120, 300),
) -> pd.DataFrame:
    """Causal validation.

    Event is known only after bucket t has fully closed.
    Entry is therefore the close of bucket t+1.
    `lost_edge_t_to_t1_return` measures the aligned move that occurred before entry became available.
    """
    if events.empty:
        return events.copy()

    rows = []
    for _, e in events.iterrows():
        i = int(e["row_index"])
        rule = str(e["rule"])
        side = -1.0 if rule == "negative_pressure_positive_basis" else 1.0
        rec = e.to_dict()

        if i + 1 >= len(x):
            rec["lost_edge_t_to_t1_return"] = np.nan
            for h in horizons_seconds:
                rec[f"causal_return_{h}s"] = np.nan
            rows.append(rec)
            continue

        signal_price = float(x.loc[i, "fut_close"])
        entry_i = i + 1
        entry_price = float(x.loc[entry_i, "fut_close"])

        rec["lost_edge_t_to_t1_return"] = (entry_price / signal_price - 1.0) * side

        for h in horizons_seconds:
            steps = max(1, int(np.ceil(float(h) / float(bucket_seconds))))
            exit_i = entry_i + steps
            if exit_i >= len(x):
                rec[f"causal_return_{h}s"] = np.nan
            else:
                exit_price = float(x.loc[exit_i, "fut_close"])
                rec[f"causal_return_{h}s"] = (exit_price / entry_price - 1.0) * side

        rows.append(rec)

    return pd.DataFrame(rows)


def summarize_causal_validation(
    events: pd.DataFrame,
    horizons_seconds=(5, 15, 30, 60, 120, 300),
    costs_bps=(0, 2, 5),
    min_sample: int = 20,
) -> pd.DataFrame:
    if events.empty:
        return pd.DataFrame()

    rows = []
    for (year, rule), g in events.groupby(["year", "rule"]):
        if len(g) < min_sample:
            continue

        lost = g["lost_edge_t_to_t1_return"].dropna()
        lost_mean_bps = float((lost / BP).mean()) if len(lost) else np.nan
        lost_median_bps = float((lost / BP).median()) if len(lost) else np.nan

        for h in horizons_seconds:
            vals = g[f"causal_return_{h}s"].dropna()
            if len(vals) < min_sample:
                continue

            gross_bps = vals / BP

            for cost in costs_bps:
                net = gross_bps - float(cost)
                pos = net[net > 0].sum()
                neg = -net[net < 0].sum()
                pf = float(pos / neg) if neg > 0 else float("inf")

                rows.append({
                    "symbol": "ETHUSDT",
                    "year": int(year),
                    "rule": rule,
                    "horizon_seconds": int(h),
                    "cost_bps": float(cost),
                    "count": int(len(vals)),
                    "lost_edge_mean_bps": lost_mean_bps,
                    "lost_edge_median_bps": lost_median_bps,
                    "mean_gross_bps": float(gross_bps.mean()),
                    "median_gross_bps": float(gross_bps.median()),
                    "mean_net_bps": float(net.mean()),
                    "median_net_bps": float(net.median()),
                    "positive_rate": float((net > 0).mean()),
                    "profit_factor": pf,
                })

    return pd.DataFrame(rows)


EXECUTION_SCENARIOS = {
    "maker_maker": {"entry_fee_bps": 0.0, "exit_fee_bps": 0.0},
    "maker_taker": {"entry_fee_bps": 0.0, "exit_fee_bps": 0.0},
    "taker_taker": {"entry_fee_bps": 0.0, "exit_fee_bps": 0.0},
}


def build_frozen_eth_strategy_events(
    x: pd.DataFrame,
    events: pd.DataFrame,
    bucket_seconds: int = 5,
    hold_seconds: int = 60,
) -> pd.DataFrame:
    """Convert the two frozen ETH rules into strictly causal trade candidates.

    Signal is known after bucket t closes.
    Entry = close of t+1 bucket.
    Exit = fixed hold_seconds after entry.
    No stop/target/threshold optimization is introduced here.
    """
    rows = []
    hold_steps = max(1, int(np.ceil(float(hold_seconds) / float(bucket_seconds))))

    for _, e in events.iterrows():
        i = int(e["row_index"])
        if i + 1 >= len(x):
            continue

        entry_i = i + 1
        exit_i = entry_i + hold_steps
        if exit_i >= len(x):
            continue

        rule = str(e["rule"])
        side = -1 if rule == "negative_pressure_positive_basis" else 1

        entry_price = float(x.loc[entry_i, "fut_close"])
        exit_price = float(x.loc[exit_i, "fut_close"])
        gross_return = (exit_price / entry_price - 1.0) * side

        rows.append({
            **e.to_dict(),
            "side": "short" if side < 0 else "long",
            "entry_row": entry_i,
            "exit_row": exit_i,
            "entry_ts": int(x.loc[entry_i, "ts"]),
            "exit_ts": int(x.loc[exit_i, "ts"]),
            "entry_price": entry_price,
            "exit_price": exit_price,
            "gross_return": gross_return,
            "gross_bps": gross_return / BP,
        })

    return pd.DataFrame(rows)


def enforce_single_position(candidates: pd.DataFrame) -> pd.DataFrame:
    """Chronological one-position-at-a-time execution. Earlier signal wins."""
    if candidates.empty:
        return candidates.copy()

    c = candidates.sort_values(["entry_ts", "ts"]).reset_index(drop=True)
    accepted = []
    current_exit = -1

    for _, row in c.iterrows():
        entry_ts = int(row["entry_ts"])
        if entry_ts < current_exit:
            continue
        accepted.append(row.to_dict())
        current_exit = int(row["exit_ts"])

    return pd.DataFrame(accepted)


def apply_execution_scenario(
    trades: pd.DataFrame,
    scenario_name: str,
    entry_fee_bps: float,
    exit_fee_bps: float,
    slippage_bps: float = 0.0,
) -> pd.DataFrame:
    """Apply explicit execution frictions to already-frozen trades."""
    out = trades.copy()
    total_cost_bps = float(entry_fee_bps) + float(exit_fee_bps) + float(slippage_bps)
    out["scenario"] = scenario_name
    out["entry_fee_bps"] = float(entry_fee_bps)
    out["exit_fee_bps"] = float(exit_fee_bps)
    out["slippage_bps"] = float(slippage_bps)
    out["total_cost_bps"] = total_cost_bps
    out["net_bps"] = out["gross_bps"].astype(float) - total_cost_bps
    out["net_return"] = out["net_bps"] * BP
    return out


def simulate_equity(
    trades: pd.DataFrame,
    initial_balance: float = 10000.0,
    risk_fraction: float = 1.0,
) -> tuple[pd.DataFrame, dict]:
    """Simple chronological equity simulation.

    risk_fraction is capital fraction allocated notionally to each trade.
    No leverage optimization or compounding trick is introduced.
    """
    if initial_balance <= 0:
        raise ValueError("initial_balance must be positive")
    if not (0 < risk_fraction <= 1):
        raise ValueError("risk_fraction must satisfy 0 < risk_fraction <= 1")

    if trades.empty:
        return trades.copy(), {
            "trades": 0,
            "ending_balance": initial_balance,
            "roi": 0.0,
            "max_drawdown": 0.0,
            "profit_factor": np.nan,
            "win_rate": np.nan,
        }

    t = trades.sort_values("entry_ts").reset_index(drop=True).copy()
    balance = float(initial_balance)
    peak = balance
    max_dd = 0.0
    pnls = []
    balances = []

    for _, row in t.iterrows():
        exposure = balance * risk_fraction
        pnl = exposure * float(row["net_return"])
        balance += pnl
        peak = max(peak, balance)
        dd = (balance / peak - 1.0) if peak > 0 else 0.0
        max_dd = min(max_dd, dd)
        pnls.append(pnl)
        balances.append(balance)

    t["pnl"] = pnls
    t["balance_after"] = balances

    pnl_series = pd.Series(pnls, dtype=float)
    pos = pnl_series[pnl_series > 0].sum()
    neg = -pnl_series[pnl_series < 0].sum()
    pf = float(pos / neg) if neg > 0 else float("inf")

    summary = {
        "trades": int(len(t)),
        "ending_balance": float(balance),
        "roi": float(balance / initial_balance - 1.0),
        "max_drawdown": float(max_dd),
        "profit_factor": pf,
        "win_rate": float((pnl_series > 0).mean()),
        "avg_trade_bps": float(t["net_bps"].mean()),
        "median_trade_bps": float(t["net_bps"].median()),
    }
    return t, summary


def yearly_strategy_summary(trades: pd.DataFrame) -> pd.DataFrame:
    if trades.empty:
        return pd.DataFrame()
    rows = []
    for (scenario, year), g in trades.groupby(["scenario", "year"]):
        net = g["net_bps"].astype(float)
        pos = net[net > 0].sum()
        neg = -net[net < 0].sum()
        pf = float(pos / neg) if neg > 0 else float("inf")
        rows.append({
            "scenario": scenario,
            "year": int(year),
            "trades": int(len(g)),
            "mean_net_bps": float(net.mean()),
            "median_net_bps": float(net.median()),
            "win_rate": float((net > 0).mean()),
            "profit_factor": pf,
        })
    return pd.DataFrame(rows)


def contribution_summary(trades: pd.DataFrame) -> pd.DataFrame:
    """Break strategy contribution down by scenario, year, rule and side."""
    if trades.empty:
        return pd.DataFrame()

    rows = []
    groupings = [
        ("rule", ["scenario", "year", "rule"]),
        ("side", ["scenario", "year", "side"]),
        ("rule_all_years", ["scenario", "rule"]),
        ("side_all_years", ["scenario", "side"]),
    ]

    for scope, cols in groupings:
        for keys, g in trades.groupby(cols):
            if not isinstance(keys, tuple):
                keys = (keys,)
            net = g["net_bps"].astype(float)
            pnl = g["pnl"].astype(float) if "pnl" in g.columns else pd.Series(dtype=float)

            pos = net[net > 0].sum()
            neg = -net[net < 0].sum()
            pf = float(pos / neg) if neg > 0 else float("inf")

            row = {
                "scope": scope,
                "trades": int(len(g)),
                "mean_net_bps": float(net.mean()),
                "median_net_bps": float(net.median()),
                "win_rate": float((net > 0).mean()),
                "profit_factor": pf,
                "total_pnl": float(pnl.sum()) if len(pnl) else np.nan,
            }
            for col, val in zip(cols, keys):
                row[col] = val
            rows.append(row)

    return pd.DataFrame(rows)


def chronological_yearly_equity(
    trades: pd.DataFrame,
    initial_balance: float = 10000.0,
    risk_fraction: float = 1.0,
) -> pd.DataFrame:
    """Simulate each calendar year independently from the same starting balance.

    This gives comparable ROI/DD by year without contamination from previous-year compounding.
    """
    if trades.empty:
        return pd.DataFrame()

    rows = []
    for (scenario, year), g in trades.groupby(["scenario", "year"]):
        equity, summary = simulate_equity(
            g.sort_values("entry_ts"),
            initial_balance=initial_balance,
            risk_fraction=risk_fraction,
        )
        rows.append({
            "scenario": scenario,
            "year": int(year),
            "trades": summary["trades"],
            "ending_balance": summary["ending_balance"],
            "roi": summary["roi"],
            "max_drawdown": summary["max_drawdown"],
            "profit_factor": summary["profit_factor"],
            "win_rate": summary["win_rate"],
            "avg_trade_bps": summary["avg_trade_bps"],
            "median_trade_bps": summary["median_trade_bps"],
        })
    return pd.DataFrame(rows)


def add_regime_features(
    x: pd.DataFrame,
    events: pd.DataFrame,
    lookback_buckets: int = 120,
) -> pd.DataFrame:
    """Attach only information observable at signal time.

    Features:
    - realized volatility of futures returns
    - short trend over lookback
    - absolute basis magnitude
    - absolute joint-pressure z
    - activity via futures notional z
    """
    if events.empty:
        return events.copy()

    z = x.copy()
    min_periods = max(20, lookback_buckets // 4)

    fut_ret = z["fut_close"].pct_change()
    z["_rv"] = fut_ret.rolling(lookback_buckets, min_periods=min_periods).std()
    z["_trend"] = z["fut_close"] / z["fut_close"].shift(lookback_buckets) - 1.0

    notional_mean = z["fut_notional"].rolling(lookback_buckets, min_periods=min_periods).mean()
    notional_std = z["fut_notional"].rolling(lookback_buckets, min_periods=min_periods).std().replace(0, np.nan)
    z["_activity_z"] = (z["fut_notional"] - notional_mean) / notional_std

    rows = []
    for _, e in events.iterrows():
        i = int(e["row_index"])
        if i >= len(z):
            continue
        rec = e.to_dict()
        rec.update({
            "regime_volatility": float(z.loc[i, "_rv"]) if pd.notna(z.loc[i, "_rv"]) else np.nan,
            "regime_trend": float(z.loc[i, "_trend"]) if pd.notna(z.loc[i, "_trend"]) else np.nan,
            "regime_abs_basis_bps": abs(float(z.loc[i, "basis_bps"])),
            "regime_abs_pressure_z": abs(float(e["joint_pressure_z"])),
            "regime_activity_z": float(z.loc[i, "_activity_z"]) if pd.notna(z.loc[i, "_activity_z"]) else np.nan,
        })
        rows.append(rec)
    return pd.DataFrame(rows)


def assign_regime_buckets(events: pd.DataFrame) -> pd.DataFrame:
    """Use broad descriptive buckets, not optimized thresholds."""
    if events.empty:
        return events.copy()

    out = events.copy()

    # Fixed broad bins chosen for interpretation, not fit to PnL.
    out["pressure_bucket"] = pd.cut(
        out["regime_abs_pressure_z"],
        bins=[0, 2.5, 3.0, 4.0, np.inf],
        labels=["2.0-2.5", "2.5-3.0", "3.0-4.0", "4.0+"],
        right=False,
    )

    out["basis_bucket"] = pd.cut(
        out["regime_abs_basis_bps"],
        bins=[0, 2, 5, 10, np.inf],
        labels=["0-2bp", "2-5bp", "5-10bp", "10+bp"],
        right=False,
    )

    out["trend_bucket"] = pd.cut(
        out["regime_trend"].abs(),
        bins=[0, 0.002, 0.005, 0.01, np.inf],
        labels=["flat", "mild", "strong", "very_strong"],
        right=False,
    )

    out["activity_bucket"] = pd.cut(
        out["regime_activity_z"],
        bins=[-np.inf, -1, 1, 2, np.inf],
        labels=["low", "normal", "high", "extreme"],
        right=False,
    )

    return out


def regime_edge_summary(
    events: pd.DataFrame,
    min_sample: int = 30,
) -> pd.DataFrame:
    if events.empty:
        return pd.DataFrame()

    rows = []
    dimensions = [
        ("pressure_bucket", ["symbol", "year", "rule", "pressure_bucket"]),
        ("basis_bucket", ["symbol", "year", "rule", "basis_bucket"]),
        ("trend_bucket", ["symbol", "year", "rule", "trend_bucket"]),
        ("activity_bucket", ["symbol", "year", "rule", "activity_bucket"]),
        ("pressure_x_basis", ["symbol", "year", "rule", "pressure_bucket", "basis_bucket"]),
    ]

    for scope, cols in dimensions:
        for keys, g in events.groupby(cols, dropna=False, observed=True):
            if len(g) < min_sample:
                continue
            if not isinstance(keys, tuple):
                keys = (keys,)

            gross = g["gross_bps"].astype(float)
            pos = gross[gross > 0].sum()
            neg = -gross[gross < 0].sum()
            pf = float(pos / neg) if neg > 0 else float("inf")

            row = {
                "scope": scope,
                "count": int(len(g)),
                "mean_gross_bps": float(gross.mean()),
                "median_gross_bps": float(gross.median()),
                "win_rate": float((gross > 0).mean()),
                "profit_factor": pf,
            }
            for col, val in zip(cols, keys):
                row[col] = val
            rows.append(row)

    return pd.DataFrame(rows)


def cross_year_regime_consistency(summary: pd.DataFrame, min_years: int = 3) -> pd.DataFrame:
    """Aggregate only descriptive bucket identities across years.

    This does not select thresholds; it reports whether the same bucket stays positive.
    """
    if summary.empty:
        return pd.DataFrame()

    rows = []
    for scope, ss in summary.groupby("scope"):
        id_cols = [c for c in ["symbol","rule","pressure_bucket","basis_bucket","trend_bucket","activity_bucket"]
                   if c in ss.columns and ss[c].notna().any()]
        if not id_cols:
            continue

        for keys, g in ss.groupby(id_cols, dropna=False):
            years = g["year"].nunique() if "year" in g.columns else 0
            if years < min_years:
                continue
            if not isinstance(keys, tuple):
                keys = (keys,)
            vals = g["mean_gross_bps"].astype(float)
            row = {
                "scope": scope,
                "years": int(years),
                "positive_year_fraction": float((vals > 0).mean()),
                "mean_of_yearly_mean_bps": float(vals.mean()),
                "worst_year_mean_bps": float(vals.min()),
                "best_year_mean_bps": float(vals.max()),
                "total_count": int(g["count"].sum()),
            }
            for col, val in zip(id_cols, keys):
                row[col] = val
            rows.append(row)

    return pd.DataFrame(rows)


FROZEN_REGIME_RULES = {
    "short_extreme_activity": {
        "rule": "negative_pressure_positive_basis",
        "activity_bucket": "extreme",
    },
    "short_basis_2_5": {
        "rule": "negative_pressure_positive_basis",
        "basis_bucket": "2-5bp",
    },
    "long_mild_trend": {
        "rule": "positive_pressure_negative_basis",
        "trend_bucket": "mild",
    },
}


def classify_frozen_regime(row) -> list[str]:
    matched = []
    for name, spec in FROZEN_REGIME_RULES.items():
        if str(row.get("rule")) != spec["rule"]:
            continue
        ok = True
        for key, value in spec.items():
            if key == "rule":
                continue
            if str(row.get(key)) != str(value):
                ok = False
                break
        if ok:
            matched.append(name)
    return matched


def expand_frozen_regime_matches(trades: pd.DataFrame) -> pd.DataFrame:
    if trades.empty:
        return trades.copy()
    rows = []
    for _, row in trades.iterrows():
        names = classify_frozen_regime(row)
        for name in names:
            rec = row.to_dict()
            rec["regime_rule"] = name
            rows.append(rec)
    return pd.DataFrame(rows)


def walk_forward_regime_validation(
    trades: pd.DataFrame,
    min_train_samples: int = 30,
    min_test_samples: int = 20,
) -> pd.DataFrame:
    """Strict out-of-time validation of frozen regime rules.

    A rule is eligible for test year Y only if prior years contain enough samples.
    No future-year statistics affect eligibility or parameters.
    """
    if trades.empty:
        return pd.DataFrame()

    rows = []
    expanded = expand_frozen_regime_matches(trades)
    if expanded.empty:
        return pd.DataFrame()

    years = sorted(int(y) for y in expanded["year"].unique())
    for test_year in [y for y in years if y > years[0]]:
        train = expanded[expanded["year"] < test_year]
        test = expanded[expanded["year"] == test_year]

        for regime_rule, tg in test.groupby("regime_rule"):
            tr = train[train["regime_rule"] == regime_rule]
            if len(tr) < min_train_samples or len(tg) < min_test_samples:
                continue

            train_gross = tr["gross_bps"].astype(float)
            test_gross = tg["gross_bps"].astype(float)

            train_pos = train_gross[train_gross > 0].sum()
            train_neg = -train_gross[train_gross < 0].sum()
            test_pos = test_gross[test_gross > 0].sum()
            test_neg = -test_gross[test_gross < 0].sum()

            rows.append({
                "regime_rule": regime_rule,
                "train_years": ";".join(map(str, sorted(tr["year"].unique()))),
                "test_year": int(test_year),
                "train_count": int(len(tr)),
                "test_count": int(len(tg)),
                "train_mean_bps": float(train_gross.mean()),
                "train_median_bps": float(train_gross.median()),
                "train_win_rate": float((train_gross > 0).mean()),
                "train_profit_factor": float(train_pos / train_neg) if train_neg > 0 else float("inf"),
                "test_mean_bps": float(test_gross.mean()),
                "test_median_bps": float(test_gross.median()),
                "test_win_rate": float((test_gross > 0).mean()),
                "test_profit_factor": float(test_pos / test_neg) if test_neg > 0 else float("inf"),
            })
    return pd.DataFrame(rows)


def frozen_regime_yearly_summary(trades: pd.DataFrame, min_sample: int = 20) -> pd.DataFrame:
    if trades.empty:
        return pd.DataFrame()
    expanded = expand_frozen_regime_matches(trades)
    if expanded.empty:
        return pd.DataFrame()

    rows = []
    for (year, regime_rule), g in expanded.groupby(["year", "regime_rule"]):
        if len(g) < min_sample:
            continue
        gross = g["gross_bps"].astype(float)
        pos = gross[gross > 0].sum()
        neg = -gross[gross < 0].sum()
        rows.append({
            "year": int(year),
            "regime_rule": regime_rule,
            "count": int(len(g)),
            "mean_gross_bps": float(gross.mean()),
            "median_gross_bps": float(gross.median()),
            "win_rate": float((gross > 0).mean()),
            "profit_factor": float(pos / neg) if neg > 0 else float("inf"),
        })
    return pd.DataFrame(rows)


FROZEN_ENGINE_RULES = {
    "short_extreme_activity": {
        "rule": "negative_pressure_positive_basis",
        "activity_bucket": "extreme",
        "side": -1,
    },
    "long_mild_trend": {
        "rule": "positive_pressure_negative_basis",
        "trend_bucket": "mild",
        "side": 1,
    },
}


def expand_engine_candidates(trades: pd.DataFrame) -> pd.DataFrame:
    if trades.empty:
        return trades.copy()
    rows = []
    for _, row in trades.iterrows():
        for name, spec in FROZEN_ENGINE_RULES.items():
            if str(row.get("rule")) != spec["rule"]:
                continue
            ok = True
            for key, value in spec.items():
                if key in {"rule", "side"}:
                    continue
                if str(row.get(key)) != str(value):
                    ok = False
                    break
            if ok:
                rec = row.to_dict()
                rec["engine_rule"] = name
                rec["engine_side"] = int(spec["side"])
                rows.append(rec)
    return pd.DataFrame(rows)


def add_exit_horizon_returns(
    x: pd.DataFrame,
    candidates: pd.DataFrame,
    bucket_seconds: int = 5,
    horizons_seconds=(15, 30, 60, 120, 300),
) -> pd.DataFrame:
    """Causal entry at t+1, fixed exits from a frozen candidate set."""
    if candidates.empty:
        return candidates.copy()

    rows = []
    for _, e in candidates.iterrows():
        i = int(e["row_index"])
        entry_i = i + 1
        if entry_i >= len(x):
            continue
        entry_price = float(x.loc[entry_i, "fut_close"])
        side = int(e["engine_side"])
        rec = e.to_dict()
        rec["entry_row"] = entry_i
        rec["entry_ts"] = int(x.loc[entry_i, "ts"])
        rec["entry_price"] = entry_price

        for h in horizons_seconds:
            steps = max(1, int(np.ceil(float(h) / float(bucket_seconds))))
            exit_i = entry_i + steps
            if exit_i >= len(x):
                rec[f"gross_bps_{h}s"] = np.nan
                rec[f"exit_ts_{h}s"] = np.nan
            else:
                exit_price = float(x.loc[exit_i, "fut_close"])
                gross = (exit_price / entry_price - 1.0) * side / BP
                rec[f"gross_bps_{h}s"] = gross
                rec[f"exit_ts_{h}s"] = int(x.loc[exit_i, "ts"])
        rows.append(rec)
    return pd.DataFrame(rows)


def choose_train_exit(
    candidates: pd.DataFrame,
    train_years: list[int],
    horizons_seconds=(15, 30, 60, 120, 300),
    min_samples: int = 20,
) -> dict[str, int]:
    """Choose one exit per engine rule using only prior years.

    Selection criterion is highest mean gross bps among horizons with enough samples.
    No other parameters are optimized.
    """
    choices = {}
    train = candidates[candidates["year"].isin(train_years)]
    for rule, g in train.groupby("engine_rule"):
        best_h = None
        best_mean = -np.inf
        for h in horizons_seconds:
            vals = g[f"gross_bps_{h}s"].dropna()
            if len(vals) < min_samples:
                continue
            m = float(vals.mean())
            if m > best_mean:
                best_mean = m
                best_h = int(h)
        if best_h is not None:
            choices[rule] = best_h
    return choices


def build_oos_trades(
    candidates: pd.DataFrame,
    test_year: int,
    chosen_exits: dict[str, int],
) -> pd.DataFrame:
    rows = []
    test = candidates[candidates["year"] == int(test_year)].copy()
    for _, row in test.iterrows():
        rule = str(row["engine_rule"])
        if rule not in chosen_exits:
            continue
        h = int(chosen_exits[rule])
        gross = row.get(f"gross_bps_{h}s")
        exit_ts = row.get(f"exit_ts_{h}s")
        if pd.isna(gross) or pd.isna(exit_ts):
            continue
        rec = row.to_dict()
        rec["selected_exit_seconds"] = h
        rec["gross_bps"] = float(gross)
        rec["exit_ts"] = int(exit_ts)
        rec["side"] = "long" if int(row["engine_side"]) > 0 else "short"
        rows.append(rec)
    return pd.DataFrame(rows)


def resolve_trade_conflicts(trades: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """One position at a time. Earlier entry wins; skipped signals are logged."""
    if trades.empty:
        return trades.copy(), pd.DataFrame()

    t = trades.sort_values(["entry_ts", "ts", "engine_rule"]).reset_index(drop=True)
    accepted = []
    skipped = []
    current_exit = -1
    current_rule = None

    for _, row in t.iterrows():
        if int(row["entry_ts"]) < current_exit:
            rec = row.to_dict()
            rec["skip_reason"] = "position_open"
            rec["blocking_rule"] = current_rule
            skipped.append(rec)
            continue

        accepted.append(row.to_dict())
        current_exit = int(row["exit_ts"])
        current_rule = str(row["engine_rule"])

    return pd.DataFrame(accepted), pd.DataFrame(skipped)


def simulate_gross_strategy(
    trades: pd.DataFrame,
    initial_balance: float = 10000.0,
    capital_fraction: float = 1.0,
) -> tuple[pd.DataFrame, dict]:
    """Chronological gross simulation with compounding and no synthetic costs."""
    if trades.empty:
        return trades.copy(), {
            "trades": 0,
            "ending_balance": initial_balance,
            "roi": 0.0,
            "max_drawdown": 0.0,
            "profit_factor": np.nan,
            "win_rate": np.nan,
            "avg_trade_bps": np.nan,
            "turnover_notional": 0.0,
        }

    if not (0 < capital_fraction <= 1):
        raise ValueError("capital_fraction must satisfy 0 < x <= 1")

    t = trades.sort_values("entry_ts").reset_index(drop=True).copy()
    balance = float(initial_balance)
    peak = balance
    max_dd = 0.0
    pnls = []
    balances = []
    turnover = 0.0

    for _, row in t.iterrows():
        exposure = balance * capital_fraction
        turnover += exposure * 2.0
        pnl = exposure * (float(row["gross_bps"]) * BP)
        balance += pnl
        peak = max(peak, balance)
        dd = balance / peak - 1.0
        max_dd = min(max_dd, dd)
        pnls.append(pnl)
        balances.append(balance)

    t["pnl"] = pnls
    t["balance_after"] = balances
    net = t["gross_bps"].astype(float)
    pos = net[net > 0].sum()
    neg = -net[net < 0].sum()

    summary = {
        "trades": int(len(t)),
        "ending_balance": float(balance),
        "roi": float(balance / initial_balance - 1.0),
        "max_drawdown": float(max_dd),
        "profit_factor": float(pos / neg) if neg > 0 else float("inf"),
        "win_rate": float((net > 0).mean()),
        "avg_trade_bps": float(net.mean()),
        "median_trade_bps": float(net.median()),
        "turnover_notional": float(turnover),
    }
    return t, summary


def yearly_gross_strategy_summary(
    trades: pd.DataFrame,
    initial_balance: float = 10000.0,
    capital_fraction: float = 1.0,
) -> pd.DataFrame:
    if trades.empty:
        return pd.DataFrame()
    rows = []
    for year, g in trades.groupby("year"):
        _, s = simulate_gross_strategy(
            g.sort_values("entry_ts"),
            initial_balance=initial_balance,
            capital_fraction=capital_fraction,
        )
        rows.append({"year": int(year), **s})
    return pd.DataFrame(rows)


def select_fixed_60s_engine_trades(candidates: pd.DataFrame) -> pd.DataFrame:
    if candidates.empty:
        return candidates.copy()
    rows = []
    for _, row in candidates.iterrows():
        gross = row.get("gross_bps_60s")
        exit_ts = row.get("exit_ts_60s")
        if pd.isna(gross) or pd.isna(exit_ts):
            continue
        rec = row.to_dict()
        rec["selected_exit_seconds"] = 60
        rec["gross_bps"] = float(gross)
        rec["exit_ts"] = int(exit_ts)
        rec["side"] = "long" if int(row["engine_side"]) > 0 else "short"
        rows.append(rec)
    return pd.DataFrame(rows)


def filter_engine_portfolio(trades: pd.DataFrame, portfolio: str) -> pd.DataFrame:
    if trades.empty:
        return trades.copy()
    if portfolio == "short_only":
        return trades[trades["engine_rule"] == "short_extreme_activity"].copy()
    if portfolio == "long_only":
        return trades[trades["engine_rule"] == "long_mild_trend"].copy()
    if portfolio == "combined":
        return trades.copy()
    raise ValueError(f"unsupported portfolio: {portfolio}")


def portfolio_oos_summary(
    trades: pd.DataFrame,
    initial_balance: float = 10000.0,
    capital_fraction: float = 1.0,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    overall_rows = []
    yearly_rows = []
    equity_frames = []

    for portfolio in ["short_only", "long_only", "combined"]:
        subset = filter_engine_portfolio(trades, portfolio)
        accepted, _ = resolve_trade_conflicts(subset)

        equity, overall = simulate_gross_strategy(
            accepted,
            initial_balance=initial_balance,
            capital_fraction=capital_fraction,
        )
        if not equity.empty:
            equity["portfolio"] = portfolio
            equity_frames.append(equity)

        overall_rows.append({"portfolio": portfolio, **overall})

        yearly = yearly_gross_strategy_summary(
            accepted,
            initial_balance=initial_balance,
            capital_fraction=capital_fraction,
        )
        if not yearly.empty:
            yearly["portfolio"] = portfolio
            yearly_rows.append(yearly)

    overall_df = pd.DataFrame(overall_rows)
    yearly_df = pd.concat(yearly_rows, ignore_index=True) if yearly_rows else pd.DataFrame()
    equity_df = pd.concat(equity_frames, ignore_index=True) if equity_frames else pd.DataFrame()
    return overall_df, yearly_df, equity_df


def add_post_shock_features(
    x: pd.DataFrame,
    rolling_buckets: int = 120,
) -> pd.DataFrame:
    """Observable shock features at each completed 5s bucket."""
    z = x.copy()
    min_periods = max(20, rolling_buckets // 4)

    z["spot_ret_1"] = z["spot_close"].pct_change()
    z["fut_ret_1"] = z["fut_close"].pct_change()
    z["basis_change_bps"] = z["basis_bps"].diff()

    for col in ["spot_ret_1", "fut_ret_1", "basis_change_bps", "spot_notional", "fut_notional"]:
        mean = z[col].rolling(rolling_buckets, min_periods=min_periods).mean()
        std = z[col].rolling(rolling_buckets, min_periods=min_periods).std().replace(0, np.nan)
        z[col + "_z"] = (z[col] - mean) / std

    # Lead classification from absolute one-bucket move.
    z["leader"] = np.where(
        z["spot_ret_1"].abs() > z["fut_ret_1"].abs(),
        "spot",
        np.where(z["fut_ret_1"].abs() > z["spot_ret_1"].abs(), "futures", "tie")
    )
    return z


def post_shock_events(
    x: pd.DataFrame,
    shock_z: float = 2.5,
    basis_change_z: float = 2.0,
    cooldown_buckets: int = 12,
) -> pd.DataFrame:
    """Discover large synchronous/asynchronous spot-futures shocks.

    Candidate requires either:
      - large spot/futures return z, or
      - large basis-change z.
    """
    rows = []
    last_i = -10**9

    for i, r in x.iterrows():
        vals = {
            "spot": float(r["spot_ret_1_z"]) if pd.notna(r["spot_ret_1_z"]) else np.nan,
            "futures": float(r["fut_ret_1_z"]) if pd.notna(r["fut_ret_1_z"]) else np.nan,
            "basis": float(r["basis_change_bps_z"]) if pd.notna(r["basis_change_bps_z"]) else np.nan,
        }
        trigger = (
            (np.isfinite(vals["spot"]) and abs(vals["spot"]) >= shock_z)
            or (np.isfinite(vals["futures"]) and abs(vals["futures"]) >= shock_z)
            or (np.isfinite(vals["basis"]) and abs(vals["basis"]) >= basis_change_z)
        )
        if not trigger:
            continue
        if i - last_i < cooldown_buckets:
            continue
        last_i = i

        spot_ret = float(r["spot_ret_1"])
        fut_ret = float(r["fut_ret_1"])
        basis_delta = float(r["basis_change_bps"])
        direction = "up" if (spot_ret + fut_ret) >= 0 else "down"

        # Who initiated the absolute move in the shock bucket?
        leader = str(r["leader"])
        if leader == "tie":
            leader = "futures" if abs(fut_ret) >= abs(spot_ret) else "spot"

        rows.append({
            "row_index": int(i),
            "ts": int(r["ts"]),
            "shock_direction": direction,
            "leader": leader,
            "spot_ret_bps": spot_ret / BP,
            "fut_ret_bps": fut_ret / BP,
            "basis_bps": float(r["basis_bps"]),
            "basis_change_bps": basis_delta,
            "spot_ret_z": vals["spot"],
            "fut_ret_z": vals["futures"],
            "basis_change_z": vals["basis"],
            "spot_activity_z": float(r["spot_notional_z"]) if pd.notna(r["spot_notional_z"]) else np.nan,
            "fut_activity_z": float(r["fut_notional_z"]) if pd.notna(r["fut_notional_z"]) else np.nan,
        })

    return pd.DataFrame(rows)


def add_post_shock_reactions(
    x: pd.DataFrame,
    events: pd.DataFrame,
    bucket_seconds: int = 5,
    horizons_seconds=(15,30,60,120,300),
) -> pd.DataFrame:
    """Measure causal forward move after event bucket closes."""
    if events.empty:
        return events.copy()

    rows = []
    for _, e in events.iterrows():
        i = int(e["row_index"])
        if i + 1 >= len(x):
            continue

        entry_i = i + 1
        entry_price = float(x.loc[entry_i, "fut_close"])
        shock_sign = 1.0 if e["shock_direction"] == "up" else -1.0
        rec = e.to_dict()
        rec["entry_ts"] = int(x.loc[entry_i, "ts"])
        rec["entry_price"] = entry_price

        for h in horizons_seconds:
            steps = max(1, int(np.ceil(float(h) / float(bucket_seconds))))
            k = entry_i + steps
            if k >= len(x):
                rec[f"continuation_bps_{h}s"] = np.nan
                rec[f"reversal_bps_{h}s"] = np.nan
            else:
                ret_bps = (float(x.loc[k, "fut_close"]) / entry_price - 1.0) / BP
                aligned = ret_bps * shock_sign
                rec[f"continuation_bps_{h}s"] = aligned
                rec[f"reversal_bps_{h}s"] = -aligned

        rows.append(rec)
    return pd.DataFrame(rows)


def _magnitude_bucket(abs_basis_change: float) -> str:
    if abs_basis_change < 5:
        return "0-5bp"
    if abs_basis_change < 10:
        return "5-10bp"
    if abs_basis_change < 20:
        return "10-20bp"
    return "20+bp"


def summarize_post_shock(
    events: pd.DataFrame,
    horizons_seconds=(15,30,60,120,300),
    min_sample: int = 30,
) -> pd.DataFrame:
    if events.empty:
        return pd.DataFrame()

    e = events.copy()
    e["basis_change_bucket"] = e["basis_change_bps"].abs().map(_magnitude_bucket)
    rows = []

    groupings = [
        ("leader_direction", ["symbol","year","leader","shock_direction"]),
        ("leader_basis_magnitude", ["symbol","year","leader","basis_change_bucket"]),
        ("leader_direction_basis", ["symbol","year","leader","shock_direction","basis_change_bucket"]),
    ]

    for scope, cols in groupings:
        for keys, g in e.groupby(cols, observed=True):
            if len(g) < min_sample:
                continue
            if not isinstance(keys, tuple):
                keys = (keys,)

            for h in horizons_seconds:
                cont = g[f"continuation_bps_{h}s"].dropna()
                rev = g[f"reversal_bps_{h}s"].dropna()
                if len(cont) < min_sample:
                    continue

                row_base = {"scope": scope, "horizon_seconds": int(h), "count": int(len(cont))}
                for c, v in zip(cols, keys):
                    row_base[c] = v

                for mode, vals in [("continuation", cont), ("reversal", rev)]:
                    pos = vals[vals > 0].sum()
                    neg = -vals[vals < 0].sum()
                    rows.append({
                        **row_base,
                        "mode": mode,
                        "mean_bps": float(vals.mean()),
                        "median_bps": float(vals.median()),
                        "positive_rate": float((vals > 0).mean()),
                        "profit_factor": float(pos/neg) if neg > 0 else float("inf"),
                    })

    return pd.DataFrame(rows)


def post_shock_consistency(summary: pd.DataFrame, min_years: int = 3) -> pd.DataFrame:
    if summary.empty:
        return pd.DataFrame()

    rows = []
    id_cols = [
        "scope","leader","shock_direction","basis_change_bucket","mode","horizon_seconds"
    ]
    usable = [c for c in id_cols if c in summary.columns]

    for keys, g in summary.groupby(usable, dropna=False, observed=True):
        years = g["year"].nunique()
        if years < min_years:
            continue
        if not isinstance(keys, tuple):
            keys = (keys,)
        means = g["mean_bps"].astype(float)
        row = {
            "years": int(years),
            "positive_year_fraction": float((means > 0).mean()),
            "mean_of_yearly_mean_bps": float(means.mean()),
            "worst_year_mean_bps": float(means.min()),
            "best_year_mean_bps": float(means.max()),
            "total_count": int(g["count"].sum()),
        }
        for c, v in zip(usable, keys):
            row[c] = v
        rows.append(row)

    return pd.DataFrame(rows)
