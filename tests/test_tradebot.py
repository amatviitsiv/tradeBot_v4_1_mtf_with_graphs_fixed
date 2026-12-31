import asyncio

import numpy as np
import pandas as pd
import pytest

from tradebot.broker import FuturesBroker, PaperBroker, Position, Store
from tradebot.features import HOUR_MS
from tradebot.risk import RiskLimits, size_position
from tradebot.simulator import MAKER, SLIPPAGE, TAKER, Exit, limit_outcomes, no_overlap, outcomes
from tradebot.strategy import TRADED_REGIMES, prepare

T0 = 1_640_995_200_000


def bars(rows):
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], dtype=float)
    df.insert(0, "open_time", T0 + np.arange(len(df)) * 300_000)
    return df


def one(rows, side, funding=((0, 0.0),)):
    rows = rows + [[100, 100, 100, 100]] * 20
    f = pd.DataFrame(funding, columns=["time", "rate"])
    return outcomes(bars(rows), f, np.array([T0]), np.array([side]), np.array([1.0]), Exit(2, 4, 1)).iloc[0]


def test_tp_long_and_short_net_of_costs():
    cost = TAKER + SLIPPAGE + MAKER
    assert one([[100, 103, 100, 102]], 1).net == pytest.approx(0.02 - cost)
    assert one([[100, 100, 97, 98]], -1).net == pytest.approx(0.02 - cost)


def test_stop_wins_when_both_hit_and_gap_is_worse_than_stop():
    assert one([[100, 103, 95, 100]], 1).reason == "SL"
    assert one([[100, 100, 100, 100], [90, 91, 89, 90]], 1).exit == 90


def test_timeout_and_funding_sign():
    base = one([[100, 100, 100, 100]], 1)
    paid = ((0, 0.0), (T0 + 600_000, 0.001))
    assert base.reason == "TIME"
    assert one([[100, 100, 100, 100]], 1, paid).net == pytest.approx(base.net - 0.001)
    assert one([[100, 100, 100, 100]], -1, paid).net == pytest.approx(base.net + 0.001)


def test_limit_entry_needs_trade_through_and_ignores_tp_on_entry_bar():
    funding = pd.DataFrame({"time": [0], "rate": [0.0]})

    def run(rows):
        m5 = bars(rows + [[100, 100, 100, 100]] * 20)
        return limit_outcomes(m5, funding, np.array([T0]), np.array([1]), np.array([99.0]), np.array([1.0]),
                              Exit(1, 2, 1), 2)
    assert run([[100, 100, 99, 100]]).empty                         # касание не исполнение
    assert run([[98, 98, 98, 98]]).empty                            # post-only отклонён
    assert run([[100, 101, 98.5, 99], [99, 99, 96, 97]]).reason[0] == "SL"
    hit = run([[100, 101, 98.5, 99], [99, 100.5, 99, 100]]).iloc[0]
    assert hit.reason == "TP" and hit.net == pytest.approx(1 / 99 - 2 * MAKER)


def test_no_overlap():
    assert no_overlap(np.array([0, 5, 10]), np.array([10, 12, 20])).tolist() == [True, False, True]


def test_risk_limits():
    lim = RiskLimits(risk_per_trade=0.01, max_same_side=1)
    assert size_position(1000, 100, 2, 1, "A", [], lim) == pytest.approx(500)
    assert size_position(1000, 100, 2, 1, "A", [("A", -1, 1)], lim) == 0
    assert size_position(1000, 100, 2, 1, "B", [("A", 1, 1)], lim) == 0
    assert size_position(1000, 100, 2, -1, "B", [("A", 1, 1800)], lim) == 0
    assert size_position(1000, 100, float("nan"), 1, "A", [], lim) == 0


def synthetic(n=3200, seed=3):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.standard_t(3, n) * 0.004))
    open_ = np.r_[100, close[:-1]]
    vol = rng.lognormal(0, 1, n)
    h1 = pd.DataFrame({"open_time": T0 + np.arange(n) * HOUR_MS, "open": open_,
                       "high": np.maximum(open_, close) * 1.002, "low": np.minimum(open_, close) * 0.998,
                       "close": close, "volume": vol, "taker_base": vol * rng.uniform(0.3, 0.7, n)})
    funding = pd.DataFrame({"time": T0 + np.arange(n // 8) * 8 * HOUR_MS, "rate": rng.normal(0, 1e-4, n // 8)})
    return h1, funding


def test_signals_never_use_the_future_and_match_the_live_window():
    """Сигнал по обрезанной истории (как в live, 1500 часов) = сигналу в бектесте."""
    h1, funding = synthetic()
    full = prepare(h1, funding, h1)
    fired = np.flatnonzero(full["side"].to_numpy())
    assert len(fired) > 10
    assert set(full.loc[fired, "regime"]) <= set(TRADED_REGIMES)
    checked = [i for i in [*fired[-25:], *range(3000, 3010)] if i >= 1500]
    assert len(checked) > 12
    for i in checked:
        past = h1.iloc[i - 1498:i + 1].reset_index(drop=True)
        known = funding[funding["time"] <= h1["open_time"][i] + HOUR_MS].tail(100).reset_index(drop=True)
        last = prepare(past, known, past).iloc[-1]
        assert (last["side"], last["rule"], last["regime"]) == tuple(full.loc[i, ["side", "rule", "regime"]])


def pos(**kw):
    return Position(**({"symbol": "BTCUSDT", "side": 1, "qty": 1.0, "entry": 100.0, "atr": 1.0, "opened_ms": T0,
                        "regime": "RANGE", "rule": "R", "tag": "x"} | kw))


class FakeREST:
    def __init__(self, fail=()):
        self.amount, self.calls, self.algo, self.orders, self.fail = 0.0, [], [], [], fail

    async def funding(self, *_a, **_k):
        return []

    async def exchange_info(self):
        return {"symbols": [{"symbol": "BTCUSDT", "filters": [
            {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
            {"filterType": "LOT_SIZE", "stepSize": "0.001"},
            {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
            {"filterType": "MIN_NOTIONAL", "notional": "50"}]}]}

    async def signed(self, method, path, **p):
        self.calls.append((method, path, p))
        if (method, path) in self.fail:
            raise RuntimeError("биржа отказала")
        if path == "positionSide/dual":
            return {"dualSidePosition": False}
        if path == "positionRisk":
            return [{"symbol": "BTCUSDT", "positionAmt": str(self.amount), "entryPrice": "100"}]
        if path == "openAlgoOrders":
            return self.algo
        if path == "openOrders":
            return self.orders
        if path == "income":
            return [{"incomeType": "REALIZED_PNL", "income": "2"}, {"incomeType": "TRANSFER", "income": "99"}]
        if (method, path) == ("post", "algoOrder"):
            self.algo.append(p)
        if (method, path) == ("post", "order"):
            if p["type"] == "MARKET":
                self.amount = 0.0 if "reduceOnly" in p else float(p["quantity"])
            else:
                self.orders.append({"clientOrderId": p["newClientOrderId"]})
        return {}


def test_paper_survives_restart_and_closes(tmp_path):
    async def go():
        path = tmp_path / "s.json"
        await PaperBroker(FakeREST(), Store(path), 1000).open(pos(), 100.0)
        broker = PaperBroker(FakeREST(), Store(path), 1000)
        assert await broker.on_price("BTCUSDT", 101, T0 + 1) == []
        assert "TP" in (await broker.on_price("BTCUSDT", 102.5, T0 + 2))[0]
        assert await broker.equity() == pytest.approx(1000 + 2 - 100 * (TAKER + SLIPPAGE + MAKER))
        assert not Store(path).positions
    asyncio.run(go())


def test_futures_places_protection_once_then_cleans_up(tmp_path):
    async def go():
        rest = FakeREST()
        broker = FuturesBroker(rest, Store(tmp_path / "s.json"))
        await broker.start()
        now = pos().opened_ms
        assert await broker.open(pos(), 100.0)
        await broker.sync(now)
        stops = [c for c in rest.calls if c[:2] == ("post", "algoOrder")]
        assert len(stops) == 1 and stops[0][2]["triggerPrice"] == "96.0"
        assert stops[0][2]["side"] == "SELL" and stops[0][2]["closePosition"] == "true"
        rest.amount = 0.0
        assert "+2.00" in (await broker.sync(now))[0]
        assert not broker.store.positions
        assert {c[1] for c in rest.calls if c[0] == "delete"} == {"algoOrder", "order"}
    # sync внутри open берёт текущее время, поэтому позиция должна быть свежей
    global T0
    old, T0 = T0, int(__import__("time").time() * 1000)
    try:
        asyncio.run(go())
    finally:
        T0 = old


def test_futures_flattens_if_stop_is_rejected(tmp_path):
    async def go():
        rest = FakeREST(fail={("post", "algoOrder")})
        broker = FuturesBroker(rest, Store(tmp_path / "s.json"))
        await broker.start()
        await broker.open(pos(opened_ms=int(__import__("time").time() * 1000)), 100.0)
        assert rest.amount == 0.0
    asyncio.run(go())
