from __future__ import annotations

from pathlib import Path

import pandas as pd

from research.persistent_microstructure_builder import aggregate_seconds


def cache_path(cache_root: Path, market: str, symbol: str, year: int, month: int) -> Path:
    return cache_root / market / symbol.upper() / str(int(year)) / f"{year:04d}-{month:02d}_5s.csv.gz"


def build_month_cache(raw_path: Path, destination: Path, bucket_seconds: int = 5, overwrite: bool = False) -> tuple[str, int]:
    if destination.exists() and not overwrite:
        return "skipped", -1
    destination.parent.mkdir(parents=True, exist_ok=True)
    frame = aggregate_seconds(raw_path, bucket_seconds=bucket_seconds)
    temporary = destination.with_suffix(destination.suffix + ".part")
    frame.to_csv(temporary, index=False, compression="gzip")
    temporary.replace(destination)
    return "written", len(frame)


def load_month_cache(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, compression="gzip")
