from __future__ import annotations

import argparse
import logging
from pathlib import Path
import zipfile

import numpy as np
import pandas as pd

from data_layout import DataLayout, normalize_market
from logger_setup import setup_logging

LOGGER = logging.getLogger(__name__)
MINUTE_MS = 60_000
RAW_COLUMNS = ["agg_trade_id", "price", "quantity", "first_trade_id", "last_trade_id", "timestamp", "buyer_is_maker"]


def _args():
    p=argparse.ArgumentParser(description="Build aligned 1-minute flow caches for spot/futures price-discovery research")
    p.add_argument("--symbols",nargs="+",default=["BTCUSDT","ETHUSDT"])
    p.add_argument("--markets",nargs="+",default=["futures","spot"])
    p.add_argument("--years",nargs="+",type=int,required=True)
    p.add_argument("--chunksize",type=int,default=750_000)
    p.add_argument("--force",action="store_true")
    return p.parse_args()


def _csv_handle(path: Path):
    if path.suffix.lower()==".zip":
        archive=zipfile.ZipFile(path)
        names=[n for n in archive.namelist() if n.lower().endswith(".csv")]
        if len(names)!=1:
            archive.close(); raise ValueError(f"expected exactly one CSV in {path}, found {len(names)}")
        return archive,archive.open(names[0])
    return None,path.open("rb")


def _has_header(path: Path)->bool:
    archive,raw=_csv_handle(path)
    try: first=raw.readline().decode("utf-8",errors="replace").strip().lower()
    finally:
        raw.close(); archive.close() if archive else None
    return any(x in first for x in ("price","timestamp","agg_trade_id","aggtradeid"))


def _read_chunks(path: Path,chunksize:int):
    header=0 if _has_header(path) else None
    archive,raw=_csv_handle(path)
    try:
        reader=pd.read_csv(raw,header=header,names=None if header==0 else RAW_COLUMNS,usecols=list(range(7)),chunksize=chunksize,low_memory=False)
        for chunk in reader:
            if header==0:
                chunk=chunk.iloc[:,:7].copy(); chunk.columns=RAW_COLUMNS
            yield chunk
    finally:
        raw.close(); archive.close() if archive else None


def _to_bool(s:pd.Series)->pd.Series:
    if s.dtype==bool:return s
    x=s.astype(str).str.strip().str.lower(); bad=~x.isin(["true","false","1","0"])
    if bad.any(): raise ValueError(f"unsupported buyer_is_maker values: {sorted(x[bad].unique())[:5]}")
    return x.isin(["true","1"])


def _normalize_ts_series(s:pd.Series)->pd.Series:
    ts=pd.to_numeric(s,errors="coerce")
    micro=ts>=100_000_000_000_000
    ts.loc[micro]=np.floor(ts.loc[micro]/1000.0)
    return ts


def aggregate_month(path:Path,chunksize:int)->pd.DataFrame:
    pieces=[]; processed=0
    for chunk_no,df in enumerate(_read_chunks(path,chunksize),1):
        for c in ("price","quantity","timestamp"): df[c]=pd.to_numeric(df[c],errors="coerce")
        df["timestamp"]=_normalize_ts_series(df["timestamp"])
        df=df.dropna(subset=["price","quantity","timestamp"])
        df=df[(df.price>0)&(df.quantity>0)]
        if df.empty: continue
        df["timestamp"]=df.timestamp.astype("int64")
        df["buyer_is_maker"]=_to_bool(df.buyer_is_maker)
        df["minute_start"]=(df.timestamp//MINUTE_MS)*MINUTE_MS
        df["notional"]=df.price*df.quantity
        df["buy_notional"]=np.where(~df.buyer_is_maker,df.notional,0.0)
        df["sell_notional"]=np.where(df.buyer_is_maker,df.notional,0.0)
        g=df.groupby("minute_start",sort=False)
        agg=g.agg(total_notional=("notional","sum"),buy_notional=("buy_notional","sum"),sell_notional=("sell_notional","sum"),trade_count=("notional","size"),open_ts=("timestamp","min"),close_ts=("timestamp","max"),max_trade_notional=("notional","max")).reset_index()
        oi=g.timestamp.idxmin(); ci=g.timestamp.idxmax()
        opens=df.loc[oi,["minute_start","price"]].rename(columns={"price":"open_price"})
        closes=df.loc[ci,["minute_start","price"]].rename(columns={"price":"close_price"})
        agg=agg.merge(opens,on="minute_start").merge(closes,on="minute_start")
        pieces.append(agg); processed+=len(df)
        if chunk_no%4==0: LOGGER.info("progress | file=%s chunks=%d rows=%d",path.name,chunk_no,processed)
    if not pieces:return pd.DataFrame()
    allx=pd.concat(pieces,ignore_index=True)
    sums=allx.groupby("minute_start",sort=True).agg(total_notional=("total_notional","sum"),buy_notional=("buy_notional","sum"),sell_notional=("sell_notional","sum"),trade_count=("trade_count","sum"),max_trade_notional=("max_trade_notional","max"))
    opens=allx.loc[allx.groupby("minute_start").open_ts.idxmin(),["minute_start","open_ts","open_price"]].set_index("minute_start")
    closes=allx.loc[allx.groupby("minute_start").close_ts.idxmax(),["minute_start","close_ts","close_price"]].set_index("minute_start")
    r=sums.join(opens).join(closes).reset_index()
    total=r.total_notional.replace(0,np.nan)
    r["imbalance"]=(r.buy_notional-r.sell_notional)/total
    r["top_trade_share"]=r.max_trade_notional/total
    r["minute_return"]=r.close_price/r.open_price-1.0
    r["datetime_utc"]=pd.to_datetime(r.minute_start,unit="ms",utc=True)
    r["year"]=r.datetime_utc.dt.year.astype("int16")
    LOGGER.info("aggregated | file=%s raw_rows=%d minutes=%d",path.name,processed,len(r))
    return r.sort_values("minute_start").reset_index(drop=True)


def build_year(layout:DataLayout,market:str,symbol:str,year:int,chunksize:int,force:bool)->Path:
    out=layout.derived_year_file(symbol,year,market); out.parent.mkdir(parents=True,exist_ok=True)
    if out.exists() and not force:
        LOGGER.info("cache exists, skip | market=%s symbol=%s year=%d path=%s",market,symbol,year,out); return out
    paths=layout.discover_flow_files(year,symbol,market)
    if not paths: raise FileNotFoundError(f"no {market} aggTrades found for {symbol} {year}")
    frames=[]
    for i,path in enumerate(paths,1):
        LOGGER.info("month start | market=%s symbol=%s year=%d file=%d/%d %s",market,symbol,year,i,len(paths),path.name)
        f=aggregate_month(path,chunksize)
        if not f.empty:frames.append(f)
        LOGGER.info("month done | market=%s symbol=%s year=%d file=%d/%d minutes=%d",market,symbol,year,i,len(paths),len(f))
    y=pd.concat(frames,ignore_index=True).sort_values("minute_start").drop_duplicates("minute_start",keep="last").reset_index(drop=True)
    y.to_csv(out,index=False,compression="gzip")
    LOGGER.info("year cache complete | market=%s symbol=%s year=%d minutes=%d path=%s",market,symbol,year,len(y),out)
    return out


def main()->int:
    a=_args(); setup_logging("build_market_flow_cache")
    root=Path(__file__).resolve().parents[1]; layout=DataLayout.from_project_root(root)
    for market in [normalize_market(m) for m in a.markets]:
        for symbol in [s.upper() for s in a.symbols]:
            for year in sorted(set(a.years)): build_year(layout,market,symbol,year,a.chunksize,a.force)
    return 0

if __name__=="__main__": raise SystemExit(main())
