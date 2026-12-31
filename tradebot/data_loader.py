"""Загрузчик истории Binance USDT-M Futures для бектеста (ключи API не нужны).

Источник: https://data.binance.vision (официальный публичный архив).
  * свечи: месячные архивы + дневные за месяц, который ещё не закрыт
  * funding rate: месячные архивы + REST для свежего хвоста

Каждый архив сверяется с опубликованным SHA256. Повторный запуск скачивает
только то, чего ещё нет. Итог: data/futures/<SYMBOL>_<interval>.npz и
data/futures/<SYMBOL>_funding.npz.

    python -m tradebot.data_loader --symbols BTCUSDT ETHUSDT --start 2021-10
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ARCHIVE = "https://data.binance.vision/data/futures/um"
REST = "https://fapi.binance.com"
DATA_DIR = Path("data/futures")
INTERVAL_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}
KLINE_COLS = ["open_time", "open", "high", "low", "close", "volume", "close_time",
              "quote_volume", "trades", "taker_base", "taker_quote", "ignore"]
KEEP = ["open_time", "open", "high", "low", "close", "volume", "quote_volume", "taker_base"]


def _get(url: str, retries: int = 5) -> bytes | None:
    """GET с повторами; None означает 404 (файла в архиве нет)."""
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            err: Exception = exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            err = exc
        time.sleep(2 ** attempt)
    raise RuntimeError(f"не удалось скачать {url}: {err}")


def _fetch_zip(url: str, cache: Path) -> bytes | None:
    if cache.exists():
        return cache.read_bytes()
    body = _get(url)
    if body is None:
        return None
    checksum = _get(url + ".CHECKSUM")
    if checksum is None:
        raise RuntimeError(f"нет CHECKSUM для {url}")
    if hashlib.sha256(body).hexdigest() != checksum.decode().split()[0]:
        raise RuntimeError(f"не совпала контрольная сумма: {url}")
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".part")
    tmp.write_bytes(body)
    tmp.replace(cache)
    return body


def _read_csv(body: bytes, columns: list[str]) -> pd.DataFrame:
    """В старых архивах нет строки заголовка, в новых есть."""
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        raw = archive.read(archive.namelist()[0])
    has_header = not raw[:1].isdigit()
    return pd.read_csv(io.BytesIO(raw), header=0 if has_header else None, names=columns)


def _months(start: date, end: date) -> list[date]:
    out, cur = [], start.replace(day=1)
    while cur <= end:
        out.append(cur)
        cur = (cur + timedelta(days=32)).replace(day=1)
    return out


def _kline_month(symbol: str, interval: str, month: date, today: date) -> list[pd.DataFrame]:
    raw = DATA_DIR / "raw" / symbol / interval
    name = f"{symbol}-{interval}-{month:%Y-%m}.zip"
    body = _fetch_zip(f"{ARCHIVE}/monthly/klines/{symbol}/{interval}/{name}", raw / name)
    if body is not None:
        return [_read_csv(body, KLINE_COLS)[KEEP]]
    frames, day = [], month
    while day < today and day.month == month.month:
        name = f"{symbol}-{interval}-{day:%Y-%m-%d}.zip"
        body = _fetch_zip(f"{ARCHIVE}/daily/klines/{symbol}/{interval}/{name}", raw / name)
        if body is not None:
            frames.append(_read_csv(body, KLINE_COLS)[KEEP])
        day += timedelta(days=1)
    return frames


def _fill_gaps(df: pd.DataFrame, symbol: str, interval: str) -> pd.DataFrame:
    """В месячных архивах бывают дыры в несколько дней; добираем их через REST."""
    step, times = INTERVAL_MS[interval], df["open_time"].to_numpy()
    frames = [df]
    for i in np.flatnonzero(np.diff(times) > step):
        cursor, end = int(times[i]) + step, int(times[i + 1])
        while cursor < end:
            query = urllib.parse.urlencode({"symbol": symbol, "interval": interval, "limit": 1000,
                                            "startTime": cursor, "endTime": end - 1})
            rows = json.loads(_get(f"{REST}/fapi/v1/klines?{query}") or b"[]")
            if not rows:
                break
            part = pd.DataFrame(rows, columns=KLINE_COLS)[KEEP].astype(float)
            part["open_time"] = part["open_time"].astype("int64")
            frames.append(part)
            cursor = int(part["open_time"].iloc[-1]) + step
    return (pd.concat(frames).drop_duplicates("open_time").sort_values("open_time")
            .reset_index(drop=True))


def download_klines(symbol: str, interval: str, start: date) -> pd.DataFrame:
    today = datetime.now(timezone.utc).date()
    with ThreadPoolExecutor(8) as pool:
        parts = pool.map(lambda m: _kline_month(symbol, interval, m, today), _months(start, today))
        frames = [frame for part in parts for frame in part]
    if not frames:
        raise RuntimeError(f"{symbol}: архив пуст")
    df = pd.concat(frames).drop_duplicates("open_time").sort_values("open_time")
    df = df.reset_index(drop=True)
    df["open_time"] = df["open_time"].astype("int64")
    df = _fill_gaps(df, symbol, interval)
    _save(df, f"{symbol}_{interval}")
    return df


def download_funding(symbol: str, start: date) -> pd.DataFrame:
    today = datetime.now(timezone.utc).date()
    raw = DATA_DIR / "raw" / symbol / "funding"

    def month_frame(month: date) -> pd.DataFrame | None:
        name = f"{symbol}-fundingRate-{month:%Y-%m}.zip"
        body = _fetch_zip(f"{ARCHIVE}/monthly/fundingRate/{symbol}/{name}", raw / name)
        return None if body is None else _read_csv(body, ["time", "hours", "rate"])[["time", "rate"]]

    with ThreadPoolExecutor(8) as pool:
        frames = [f for f in pool.map(month_frame, _months(start, today)) if f is not None]
    cursor = (int(max(f["time"].max() for f in frames)) + 1 if frames
              else int(datetime(start.year, start.month, 1, tzinfo=timezone.utc).timestamp() * 1000))
    while True:
        query = urllib.parse.urlencode({"symbol": symbol, "startTime": cursor, "limit": 1000})
        rows = json.loads(_get(f"{REST}/fapi/v1/fundingRate?{query}") or b"[]")
        if not rows:
            break
        frames.append(pd.DataFrame({"time": [int(r["fundingTime"]) for r in rows],
                                    "rate": [float(r["fundingRate"]) for r in rows]}))
        cursor = int(rows[-1]["fundingTime"]) + 1
        if len(rows) < 1000:
            break
    df = pd.concat(frames).drop_duplicates("time").sort_values("time").reset_index(drop=True)
    _save(df, f"{symbol}_funding")
    return df


METRICS = {"sum_open_interest": "oi", "count_toptrader_long_short_ratio": "top_acc",
           "sum_toptrader_long_short_ratio": "top_pos", "count_long_short_ratio": "crowd",
           "sum_taker_long_short_vol_ratio": "taker"}


def download_metrics(symbol: str, start: date) -> pd.DataFrame:
    """Открытый интерес и лонг/шорт: толпа (crowd), топ-трейдеры по счетам и по объёму."""
    today, raw = datetime.now(timezone.utc).date(), DATA_DIR / "raw" / symbol / "metrics"

    def day_frame(day: date) -> pd.DataFrame | None:
        name = f"{symbol}-metrics-{day}.zip"
        body = _fetch_zip(f"{ARCHIVE}/daily/metrics/{symbol}/{name}", raw / name)
        if body is None:
            return None
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            return pd.read_csv(archive.open(archive.namelist()[0]))

    with ThreadPoolExecutor(24) as pool:
        frames = [f for f in pool.map(day_frame, [start + timedelta(days=i) for i in range((today - start).days)])
                  if f is not None]
    df = pd.concat(frames, ignore_index=True)
    stamp = pd.to_datetime(df["create_time"]).to_numpy("datetime64[ms]").astype("int64")
    out = df[list(METRICS)].rename(columns=METRICS).astype(float)
    out.insert(0, "time", stamp)
    out = out.drop_duplicates("time").sort_values("time").reset_index(drop=True)
    _save(out, f"{symbol}_metrics")
    return out


def download_extra_klines(symbol: str, kind: str, start: date) -> pd.DataFrame:
    """kind: spot (свечи спота) или premium (премия фьючерса к индексу), интервал 5m."""
    root = {"spot": ARCHIVE.replace("futures/um", "spot"), "premium": ARCHIVE}[kind]
    folder = {"spot": "klines", "premium": "premiumIndexKlines"}[kind]
    raw, today = DATA_DIR / "raw" / symbol / kind, datetime.now(timezone.utc).date()

    def frame(job: tuple[str, str]) -> pd.DataFrame | None:
        period, stamp = job
        name = f"{symbol}-5m-{stamp}.zip"
        body = _fetch_zip(f"{root}/{period}/{folder}/{symbol}/5m/{name}", raw / name)
        return None if body is None else _read_csv(body, KLINE_COLS)[KEEP]

    with ThreadPoolExecutor(8) as pool:
        months = _months(start, today)
        frames = list(pool.map(frame, [("monthly", f"{m:%Y-%m}") for m in months]))
        days = [m + timedelta(days=i) for m, f in zip(months, frames) if f is None for i in range(31)]
        days = [d for d in days if d < today and d.replace(day=1) in months]
        frames += list(pool.map(frame, [("daily", f"{d}") for d in sorted(set(days))]))
    df = pd.concat([f for f in frames if f is not None], ignore_index=True)
    t = df["open_time"].astype("int64")
    df["open_time"] = t.where(t < 10**14, t // 1000)    # спот с 2025 года пишет микросекунды
    df = df.drop_duplicates("open_time").sort_values("open_time").reset_index(drop=True)
    _save(df, f"{symbol}_{kind}")
    return df


def _save(df: pd.DataFrame, name: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(DATA_DIR / f"{name}.npz", **{c: df[c].to_numpy() for c in df.columns})


def load(name: str) -> pd.DataFrame:
    path = DATA_DIR / f"{name}.npz"
    if not path.exists():
        raise FileNotFoundError(f"{path} нет, сначала: python -m tradebot.data_loader")
    with np.load(path, allow_pickle=False) as data:
        return pd.DataFrame({key: data[key] for key in data.files})


def quality(df: pd.DataFrame, interval: str) -> dict[str, int]:
    """Пропуски и битые свечи: их надо видеть до бектеста, а не после."""
    step = INTERVAL_MS[interval]
    gaps = np.diff(df["open_time"].to_numpy()) // step - 1
    body_hi = df[["open", "close"]].max(axis=1)
    body_lo = df[["open", "close"]].min(axis=1)
    return {"rows": len(df), "missing": int(gaps[gaps > 0].sum()), "max_gap": int(gaps.max()),
            "bad_ohlc": int(((df["high"] < body_hi) | (df["low"] > body_lo)).sum()),
            "zero_volume": int((df["volume"] <= 0).sum())}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT", "SOLUSDT"])
    parser.add_argument("--interval", default="5m", choices=list(INTERVAL_MS))
    parser.add_argument("--start", default="2021-10",
                        help="YYYY-MM; раньше 2022 нужен для прогрева индикаторов")
    parser.add_argument("--extra", action="store_true",
                        help="ещё открытый интерес, лонг/шорт, спот и премия")
    args = parser.parse_args()
    start = datetime.strptime(args.start, "%Y-%m").date()
    for symbol in args.symbols:
        klines = download_klines(symbol, args.interval, start)
        funding = download_funding(symbol, start)
        first, last = (pd.to_datetime(klines["open_time"].iloc[i], unit="ms") for i in (0, -1))
        print(f"{symbol}: {first} .. {last} {quality(klines, args.interval)} funding={len(funding)}",
              flush=True)
        if args.extra:
            with ThreadPoolExecutor(3) as pool:
                jobs = {"metrics": pool.submit(download_metrics, symbol, start),
                        "spot": pool.submit(download_extra_klines, symbol, "spot", start),
                        "premium": pool.submit(download_extra_klines, symbol, "premium", start)}
                print(symbol, {k: len(j.result()) for k, j in jobs.items()}, flush=True)


if __name__ == "__main__":
    main()
