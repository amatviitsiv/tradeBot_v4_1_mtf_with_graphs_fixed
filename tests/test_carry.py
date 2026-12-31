import numpy as np
import pandas as pd
import pytest

from tradebot.carry import CarryConfig, simulate

FREE = CarryConfig(spot_cost=0, perp_cost=0)


def frame(price, rate=0.0, peak=None):
    price = np.asarray(price, float)
    return pd.DataFrame({"time": np.arange(len(price)) * 28_800_000, "rate": rate, "mean21": rate,
                         "spot": price, "perp": price, "peak": price if peak is None else peak})


def test_price_moves_cancel_out():
    curve, out = simulate(frame([100, 130, 90, 170, 60, 100]), FREE)
    assert curve.to_numpy() == pytest.approx(np.ones(6))
    assert out["rebalances"] > 0


def test_short_receives_positive_funding_and_pays_negative():
    # Капитал 1 при залоге 50% даёт номинал 1/1.5.
    assert simulate(frame([100, 100], 0.001), FREE)[0].iloc[-1] == pytest.approx(1 + 0.001 / 1.5)
    assert simulate(frame([100, 100], -0.001), FREE)[0].iloc[-1] == pytest.approx(1 - 0.001 / 1.5)


def test_round_trip_costs_and_liquidation():
    curve, out = simulate(frame([100, 100]), CarryConfig())
    assert out["costs"] == pytest.approx(2 * 0.0019 / 1.5, rel=0.01)
    curve, out = simulate(frame([100, 100, 100], peak=[100, 160, 100]), FREE)
    assert out["liquidations"] == 1
