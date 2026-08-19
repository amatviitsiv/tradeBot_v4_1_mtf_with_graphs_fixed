from __future__ import annotations

import argparse
import logging
from pathlib import Path

from aggtrade_stream import iter_aggtrades
from data_layout import DataLayout, normalize_market
from logger_setup import setup_logging


def _args():
    p = argparse.ArgumentParser(description="Inspect spot/futures aggTrades archives.")
    p.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    p.add_argument("--markets", nargs="+", default=["futures", "spot"])
    p.add_argument("--years", nargs="+", type=int, required=True)
    p.add_argument("--sample-rows", type=int, default=1000)
    return p.parse_args()


def main() -> int:
    a = _args()
    setup_logging("market_aggtrades_inspection")
    log = logging.getLogger(__name__)
    root = Path(__file__).resolve().parents[1]
    layout = DataLayout.from_project_root(root)
    files = invalid = missing_groups = 0
    for market in [normalize_market(x) for x in a.markets]:
        for symbol in [x.upper() for x in a.symbols]:
            for year in a.years:
                paths = layout.discover_flow_files(year, symbol, market)
                if not paths:
                    log.error("MISSING | market=%s symbol=%s year=%d", market, symbol, year)
                    missing_groups += 1
                    continue
                for path in paths:
                    files += 1
                    try:
                        count = 0; first_ts = last_ts = None; buy_qty = sell_qty = 0.0
                        for trade in iter_aggtrades(path):
                            if first_ts is None: first_ts = trade.timestamp
                            last_ts = trade.timestamp
                            if trade.buyer_is_maker: sell_qty += trade.quantity
                            else: buy_qty += trade.quantity
                            count += 1
                            if count >= a.sample_rows: break
                        if not count: raise ValueError("no trades")
                        log.info("OK | market=%s symbol=%s rows=%d first_ts=%s last_ts=%s buy_qty=%.8f sell_qty=%.8f path=%s", market, symbol, count, first_ts, last_ts, buy_qty, sell_qty, path)
                    except Exception as exc:
                        invalid += 1
                        log.error("INVALID | market=%s symbol=%s path=%s error=%s", market, symbol, path, exc)
    log.info("inspection complete: files=%d invalid=%d missing_groups=%d", files, invalid, missing_groups)
    return 1 if invalid or missing_groups else 0


if __name__ == "__main__":
    raise SystemExit(main())
