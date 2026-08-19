from __future__ import annotations

import argparse
import hashlib
import logging
import re
import shutil
import urllib.error
import urllib.request
from pathlib import Path

from config import settings
from data_layout import DataLayout, normalize_market
from logger_setup import setup_logging

BASE_URLS = {
    "futures": "https://data.binance.vision/data/futures/um/monthly/aggTrades",
    "spot": "https://data.binance.vision/data/spot/monthly/aggTrades",
}
CHECKSUM_PATTERN = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")


def remote_name(symbol: str, year: int, month: int) -> str:
    return f"{symbol.upper()}-aggTrades-{year:04d}-{month:02d}.zip"


def download_file(url: str, destination: Path, timeout: int = 180) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response, temporary.open("wb") as output:
            shutil.copyfileobj(response, output, length=1024 * 1024)
        temporary.replace(destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch_text(url: str, timeout: int = 30) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read().decode("utf-8")


def parse_checksum(text: str, expected_name: str) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    match = CHECKSUM_PATTERN.match(line)
    if not match:
        raise ValueError(f"unsupported checksum format: {line!r}")
    digest, filename = match.groups()
    if Path(filename).name != expected_name:
        raise ValueError(f"checksum references {filename!r}, expected {expected_name!r}")
    return digest.lower()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Download official Binance monthly spot/futures aggTrades archives.")
    p.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    p.add_argument("--markets", nargs="+", default=["futures", "spot"])
    p.add_argument("--years", nargs="+", type=int, required=True)
    p.add_argument("--months", nargs="+", type=int, default=list(range(1, 13)))
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    return p


def main() -> int:
    args = build_parser().parse_args()
    setup_logging("market_aggtrades_download")
    logger = logging.getLogger(__name__)
    months = sorted(set(args.months))
    bad = [m for m in months if not 1 <= m <= 12]
    if bad:
        raise SystemExit(f"invalid months: {bad}")
    markets = [normalize_market(m) for m in args.markets]
    layout = DataLayout.from_project_root(settings.project_root, settings.data_root)
    downloaded = skipped = missing = 0
    for market in markets:
        for symbol in sorted({s.upper() for s in args.symbols}):
            for year in sorted(set(args.years)):
                for month in months:
                    filename = remote_name(symbol, year, month)
                    destination = layout.flow_symbol_year_dir(symbol, year, market) / filename
                    url = f"{BASE_URLS[market]}/{symbol}/{filename}"
                    if args.dry_run:
                        logger.info("DRY RUN | market=%s %s -> %s", market, url, destination)
                        continue
                    if destination.exists() and not args.overwrite:
                        logger.info("SKIP | market=%s exists | %s", market, destination)
                        skipped += 1
                        continue
                    try:
                        expected = parse_checksum(fetch_text(url + ".CHECKSUM"), filename)
                        download_file(url, destination)
                        actual = sha256_file(destination)
                        if actual != expected:
                            destination.unlink(missing_ok=True)
                            raise ValueError(f"checksum mismatch for {market} {filename}")
                        logger.info("OK | market=%s symbol=%s year=%d month=%02d bytes=%d", market, symbol, year, month, destination.stat().st_size)
                        downloaded += 1
                    except urllib.error.HTTPError as exc:
                        if exc.code == 404:
                            logger.warning("MISSING | market=%s symbol=%s year=%d month=%02d", market, symbol, year, month)
                            missing += 1
                            continue
                        raise
    logger.info("download complete: downloaded=%d skipped=%d missing=%d", downloaded, skipped, missing)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
