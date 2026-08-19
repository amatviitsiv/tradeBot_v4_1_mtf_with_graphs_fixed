from __future__ import annotations

import argparse
import logging
from pathlib import Path

from config import settings
from data_layout import DataLayout, normalize_market
from logger_setup import setup_logging
from research.persistent_microstructure_cache import build_month_cache, cache_path

LOGGER = logging.getLogger(__name__)


def _extract_year_month(path: Path) -> tuple[int, int]:
    parts = path.stem.split("-")
    return int(parts[-2]), int(parts[-1])


def main():
    p = argparse.ArgumentParser(description="Build reusable 5-second flow cache from raw Binance aggTrades.")
    p.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    p.add_argument("--markets", nargs="+", default=["spot", "futures"])
    p.add_argument("--years", nargs="+", type=int, default=[2022, 2023, 2024, 2025])
    p.add_argument("--bucket-seconds", type=int, default=5)
    p.add_argument("--overwrite", action="store_true")
    args = p.parse_args()
    setup_logging("build_persistent_microstructure_cache")
    layout = DataLayout.from_project_root(settings.project_root, settings.data_root)
    cache_root = layout.data_root / "data_flow_5s"
    written = skipped = 0
    for symbol in map(str.upper, args.symbols):
        for market_raw in args.markets:
            market = normalize_market(market_raw)
            for year in sorted(set(args.years)):
                raw_files = layout.discover_flow_files(year, symbol, market)
                LOGGER.info("year start | symbol=%s market=%s year=%d files=%d", symbol, market, year, len(raw_files))
                for idx, raw in enumerate(raw_files, 1):
                    y, month = _extract_year_month(raw)
                    dst = cache_path(cache_root, market, symbol, y, month)
                    LOGGER.info("month %d/%d | symbol=%s market=%s year=%d month=%02d", idx, len(raw_files), symbol, market, y, month)
                    status, rows = build_month_cache(raw, dst, bucket_seconds=args.bucket_seconds, overwrite=args.overwrite)
                    if status == "written":
                        written += 1
                        LOGGER.info("cache written | symbol=%s market=%s year=%d month=%02d rows=%d path=%s", symbol, market, y, month, rows, dst)
                    else:
                        skipped += 1
                        LOGGER.info("cache skip | symbol=%s market=%s year=%d month=%02d path=%s", symbol, market, y, month, dst)
    LOGGER.info("cache build complete | written=%d skipped=%d", written, skipped)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
