from __future__ import annotations

import argparse
import logging
from pathlib import Path

from config import settings
from data_layout import DataLayout
from historical_data import CsvInspection, inspect_csv
from logger_setup import setup_logging


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Inspect existing historical candles and funding files")
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--years", nargs="+", type=int, default=list(settings.historical_years))
    parser.add_argument("--intervals", nargs="+", default=["15m", "1h"])
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging(log_dir="logs", log_file="historical_data_inspection.log")
    logger = logging.getLogger(__name__)
    layout = DataLayout.from_project_root(settings.project_root, settings.data_root)

    total_files = 0
    invalid_files = 0
    missing_groups = 0

    logger.info("data root: %s", layout.data_root)
    for year in args.years:
        for interval in args.intervals:
            files = layout.discover_candle_files(year, args.symbol, interval)
            if not files:
                missing_groups += 1
                logger.warning("missing candles: symbol=%s interval=%s year=%s dir=%s", args.symbol, interval, year, layout.candle_year_dir(year))
                continue
            for path in files:
                total_files += 1
                invalid_files += _report(logger, inspect_csv(path), expected_kind="candles")

        liquidity_files = layout.discover_liquidity_files(year, args.symbol)
        funding_found = False
        for path in liquidity_files:
            inspection = inspect_csv(path)
            if inspection.kind != "funding" and "funding" not in path.name.lower():
                continue
            funding_found = True
            total_files += 1
            invalid_files += _report(logger, inspection, expected_kind="funding")
        if not funding_found:
            missing_groups += 1
            logger.warning(
                "missing funding: symbol=%s year=%s dir=%s",
                args.symbol,
                year,
                layout.liquidity_symbol_year_dir(args.symbol, year),
            )

    logger.info(
        "inspection complete: files=%s invalid=%s missing_groups=%s",
        total_files,
        invalid_files,
        missing_groups,
    )
    return 1 if invalid_files else 0


def _report(logger, inspection: CsvInspection, expected_kind: str) -> int:
    valid = inspection.valid and inspection.kind == expected_kind
    log = logger.info if valid else logger.error
    log(
        "%s | kind=%s columns=%s column_names=%s sampled_rows=%s path=%s errors=%s",
        "OK" if valid else "INVALID",
        inspection.kind,
        len(inspection.columns),
        list(inspection.columns),
        inspection.sample_rows,
        inspection.path,
        "; ".join(inspection.errors) or "none",
    )
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
