from __future__ import annotations

import argparse
import logging
from pathlib import Path

import pandas as pd

from data_layout import DataLayout
from logger_setup import setup_logging
from research.raw_dislocation_microstructure_builder import (
    build_relative_frame,
    combine_market_features,
    detect_large_episodes,
    extract_raw_window_features,
    label_resolution,
    summarize_labels,
)

LOGGER = logging.getLogger(__name__)


def _args():
    p = argparse.ArgumentParser(description="Raw spot/perpetual microstructure around large dislocations")
    p.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    p.add_argument("--years", nargs="+", type=int, default=[2022, 2023, 2024, 2025])
    p.add_argument("--threshold-bps", type=float, default=10.0)
    p.add_argument("--exit-bps", type=float, default=2.0)
    p.add_argument("--post-minutes", type=int, default=60)
    p.add_argument("--max-episode-minutes", type=int, default=240)
    p.add_argument("--directions", nargs="+", default=["negative_basis"])
    p.add_argument("--chunksize", type=int, default=750_000)
    p.add_argument("--min-sample", type=int, default=5)
    p.add_argument("--output-dir", default="reports")
    return p.parse_args()


def _load_cache(layout: DataLayout, symbol: str, market: str, years: list[int]) -> pd.DataFrame:
    frames = []
    for year in years:
        path = layout.derived_year_file(symbol, year, market)
        if not path.exists():
            raise FileNotFoundError(f"missing cache: {path}. Run research.build_market_flow_cache first.")
        frames.append(pd.read_csv(path, compression="gzip"))
    return pd.concat(frames, ignore_index=True)


def main() -> int:
    a = _args()
    setup_logging("raw_dislocation_microstructure_lab")
    root = Path(__file__).resolve().parents[1]
    layout = DataLayout.from_project_root(root)
    out = Path(a.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    all_events = []
    all_summary = []
    directions = set(a.directions)

    for symbol in [s.upper() for s in a.symbols]:
        LOGGER.info("symbol start | %s", symbol)
        spot_cache = _load_cache(layout, symbol, "spot", a.years)
        fut_cache = _load_cache(layout, symbol, "futures", a.years)
        relative = build_relative_frame(spot_cache, fut_cache)
        episodes = detect_large_episodes(relative, a.threshold_bps, a.exit_bps, a.max_episode_minutes)
        episodes = label_resolution(relative, episodes, a.post_minutes)
        episodes = episodes[episodes["direction"].isin(directions)].reset_index(drop=True)
        if episodes.empty:
            LOGGER.info("no selected episodes | symbol=%s", symbol)
            continue
        episodes.insert(0, "symbol", symbol)

        LOGGER.info("episodes selected | symbol=%s count=%d", symbol, len(episodes))
        spot_paths = []
        fut_paths = []
        for year in sorted(set(a.years)):
            spot_paths.extend(layout.discover_flow_files(year, symbol, "spot"))
            fut_paths.extend(layout.discover_flow_files(year, symbol, "futures"))

        LOGGER.info("raw spot extraction start | symbol=%s files=%d", symbol, len(spot_paths))
        spot_features = extract_raw_window_features(spot_paths, episodes, "spot", a.chunksize)
        LOGGER.info("raw futures extraction start | symbol=%s files=%d", symbol, len(fut_paths))
        fut_features = extract_raw_window_features(fut_paths, episodes, "futures", a.chunksize)

        combined = combine_market_features(episodes, spot_features, fut_features)
        all_events.append(combined)
        summary = summarize_labels(combined, a.min_sample)
        if not summary.empty:
            all_summary.append(summary)
        LOGGER.info("symbol complete | symbol=%s events=%d", symbol, len(combined))

    events_out = pd.concat(all_events, ignore_index=True) if all_events else pd.DataFrame()
    summary_out = pd.concat(all_summary, ignore_index=True) if all_summary else pd.DataFrame()
    events_out.to_csv(out / "raw_dislocation_microstructure_events.csv", index=False)
    summary_out.to_csv(out / "raw_dislocation_microstructure_summary.csv", index=False)
    LOGGER.info("raw microstructure complete | events=%d summary_rows=%d", len(events_out), len(summary_out))
    if not summary_out.empty:
        print(summary_out.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
