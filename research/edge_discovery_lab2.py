from __future__ import annotations

import argparse
import logging
from pathlib import Path
import pandas as pd

from config import settings
from data_layout import DataLayout
from logger_setup import setup_logging
from research.persistent_microstructure_builder import (
    add_post_shock_features,
    add_post_shock_reactions,
    merge_markets,
    post_shock_consistency,
    post_shock_events,
    summarize_post_shock,
)
from research.persistent_microstructure_cache import cache_path, load_month_cache

LOGGER=logging.getLogger(__name__)

def main():
    p=argparse.ArgumentParser(description="Edge Discovery Lab #2: post-shock spot/futures dislocation")
    p.add_argument("--symbols",nargs="+",default=["BTCUSDT","ETHUSDT"])
    p.add_argument("--years",nargs="+",type=int,default=[2022,2023,2024,2025])
    p.add_argument("--bucket-seconds",type=int,default=5)
    p.add_argument("--rolling-seconds",type=int,default=600)
    p.add_argument("--shock-z",type=float,default=2.5)
    p.add_argument("--basis-change-z",type=float,default=2.0)
    p.add_argument("--cooldown-seconds",type=int,default=60)
    p.add_argument("--horizons-seconds",nargs="+",type=int,default=[15,30,60,120,300])
    p.add_argument("--min-sample",type=int,default=30)
    p.add_argument("--output-dir",default="reports")
    a=p.parse_args()

    setup_logging("edge_discovery_lab2")
    layout=DataLayout.from_project_root(settings.project_root,settings.data_root)
    cache_root=layout.data_root/"data_flow_5s"
    out=Path(a.output_dir); out.mkdir(parents=True,exist_ok=True)

    all_events=[]
    for symbol in map(str.upper,a.symbols):
        for year in a.years:
            for month in range(1,13):
                sp=cache_path(cache_root,"spot",symbol,year,month)
                fp=cache_path(cache_root,"futures",symbol,year,month)
                if not sp.exists() or not fp.exists():
                    continue

                LOGGER.info("month | symbol=%s year=%d month=%02d",symbol,year,month)
                s=load_month_cache(sp); f=load_month_cache(fp)
                x=merge_markets(s,f)
                lookback=max(20,a.rolling_seconds//a.bucket_seconds)
                x=add_post_shock_features(x,lookback)

                ev=post_shock_events(
                    x,
                    shock_z=a.shock_z,
                    basis_change_z=a.basis_change_z,
                    cooldown_buckets=max(1,a.cooldown_seconds//a.bucket_seconds),
                )
                ev=add_post_shock_reactions(
                    x,ev,a.bucket_seconds,a.horizons_seconds
                )
                if not ev.empty:
                    ev.insert(0,"year",year)
                    ev.insert(0,"symbol",symbol)
                    all_events.append(ev)

                LOGGER.info(
                    "month complete | symbol=%s year=%d month=%02d events=%d",
                    symbol,year,month,len(ev)
                )

    events=pd.concat(all_events,ignore_index=True) if all_events else pd.DataFrame()
    summary=summarize_post_shock(events,a.horizons_seconds,a.min_sample)
    consistency=post_shock_consistency(summary,min_years=3)

    events.to_csv(out/"post_shock_events.csv",index=False)
    summary.to_csv(out/"post_shock_summary.csv",index=False)
    consistency.to_csv(out/"post_shock_consistency.csv",index=False)

    LOGGER.info(
        "complete | events=%d summary_rows=%d consistency_rows=%d",
        len(events),len(summary),len(consistency)
    )
    if not consistency.empty:
        print(consistency.to_string(index=False))
    return 0

if __name__=="__main__":
    raise SystemExit(main())
