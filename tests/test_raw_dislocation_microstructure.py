import numpy as np
import pandas as pd

from research.raw_dislocation_microstructure_builder import (
    build_relative_frame,
    combine_market_features,
    detect_large_episodes,
    label_resolution,
)


def _cache_case(futures_recovers=True):
    n = 120
    ts = np.arange(n) * 60_000
    spot_price = np.full(n, 100.0)
    fut_price = np.full(n, 100.0)
    if futures_recovers:
        fut_price[40:45] = [99.85, 99.87, 99.90, 99.95, 99.99]
    else:
        fut_price[40:] = 99.85
        spot_price[40:45] = [100.0, 99.98, 99.94, 99.88, 99.86]
        spot_price[45:] = 99.85
    common = {
        "minute_start": ts,
        "imbalance": np.zeros(n),
        "total_notional": np.full(n, 1000.0),
        "trade_count": np.full(n, 100),
    }
    return (
        pd.DataFrame({**common, "close_price": spot_price}),
        pd.DataFrame({**common, "close_price": fut_price}),
    )


def test_resolution_labels_futures_recovery():
    s, f = _cache_case(True)
    x = build_relative_frame(s, f)
    e = detect_large_episodes(x, 10, 2, 60)
    z = label_resolution(x, e, 60)
    assert z.iloc[0].resolution_driver == "futures_to_spot"


def test_resolution_labels_spot_move():
    s, f = _cache_case(False)
    x = build_relative_frame(s, f)
    e = detect_large_episodes(x, 10, 2, 60)
    z = label_resolution(x, e, 60)
    assert z.iloc[0].resolution_driver == "spot_to_futures"


def test_combine_builds_flow_gaps():
    events = pd.DataFrame({"symbol": ["ETHUSDT"], "start_ts": [0], "resolution_driver": ["futures_to_spot"]})
    spot = pd.DataFrame({"event_id": [0], "market": ["spot"], "pre10_0_imbalance": [-0.1], "post0_10_imbalance": [0.0]})
    fut = pd.DataFrame({"event_id": [0], "market": ["futures"], "pre10_0_imbalance": [-0.8], "post0_10_imbalance": [0.2]})
    x = combine_market_features(events, spot, fut)
    assert abs(x.loc[0, "pre10_0_flow_gap"] + 0.7) < 1e-12
    assert abs(x.loc[0, "fut_flow_reversal_10s"] - 1.0) < 1e-12


def test_extract_raw_zip_window(tmp_path):
    import zipfile
    from pathlib import Path
    from research.raw_dislocation_microstructure_builder import extract_raw_window_features

    zip_path = tmp_path / "BTCUSDT-aggTrades-2024-01.zip"
    csv_name = "BTCUSDT-aggTrades-2024-01.csv"
    # Event at 2024-01-01 00:01:00 UTC. Two aggressive sells before, two buys after.
    base = 1704067260000
    rows = [
        f"1,100,1,1,1,{base-9000},true\n",
        f"2,99.9,2,2,2,{base-5000},true\n",
        f"3,100.1,1,3,3,{base+3000},false\n",
        f"4,100.2,2,4,4,{base+7000},false\n",
    ]
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(csv_name, "".join(rows))

    events = pd.DataFrame({"start_ts": [base]})
    out = extract_raw_window_features([zip_path], events, "futures", chunksize=100)
    assert len(out) == 1
    assert out.loc[0, "pre10_0_trade_count"] == 2
    assert out.loc[0, "post0_10_trade_count"] == 2
    assert out.loc[0, "pre10_0_imbalance"] < 0
    assert out.loc[0, "post0_10_imbalance"] > 0
