import asyncio

import numpy as np
import pandas as pd
import pytest

from live_runner import status_text
from tradebot.account import FEE, SLIP_MAJOR, SPOT_FEE, STOP, Account, Rules, plan, round_down
from tradebot.executor import FuturesExecutor, PaperExecutor, State
from tradebot.portfolio import MAX_GROSS, target_weights
from tradebot.universe import DAY_MS, tradable

PX = {"BTCUSDT": 100.0, "ETHUSDT": 10.0}


def market(n=420, k=40, seed=1):
    rng = np.random.default_rng(seed)
    days = pd.date_range("2024-01-01", periods=n)
    cols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", *(f"C{i}USDT" for i in range(k))]
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, 0.04, (n, len(cols))), axis=0)), days, cols)
    return close, pd.DataFrame(rng.lognormal(16, 1, close.shape), days, cols), pd.DataFrame(
        rng.normal(1e-4, 3e-4, close.shape), days, cols)


def test_weights_do_not_use_the_future_and_match_the_live_window():
    frames = market()
    full = target_weights(*frames)
    assert full.abs().sum(axis=1).max() <= MAX_GROSS + 1e-9
    for i in (330, 377, 419):
        live = target_weights(*(x.iloc[i - 299:i + 1] for x in frames)).iloc[-1]
        assert np.allclose(live, full.iloc[i], atol=1e-3)


def test_delisted_coin_gets_zero_weight():
    close, turnover, funding = market()
    close.iloc[-3:, 5] = np.nan
    assert target_weights(close, turnover, funding).iloc[-1, 5] == 0


def test_round_down():
    assert round_down(0.0299, 0.001) == 0.029
    assert round_down(0.0299999999999, 0.001) == 0.03      # шум float, а не нехватка шага
    assert round_down(-1234.9, 100) == -1200
    assert round_down(0.3, 0.1) == 0.3


def test_plan_reduces_first_respects_band_and_closes_dust():
    held = {"A": 1.0, "B": 1.0, "C": 1.0}
    px = dict.fromkeys("ABCD", 100.0)
    out = plan({"A": 0.101, "B": 0.05, "D": 0.1}, held, px, 1000, {}, 0.0025)
    assert [(s, round(d, 6), r) for s, d, r in out] == [("B", -0.5, True), ("C", -1.0, True), ("D", 1.0, False)]
    assert plan({"A": 0.004}, {}, px, 1000, {}, 0) == []        # меньше минимального ордера


def test_account_flip_and_costs():
    a = Account(1000)
    a.trade("BTCUSDT", 2, 100)
    a.trade("BTCUSDT", -3, 110)
    assert a.qty["BTCUSDT"] == -1 and a.entry["BTCUSDT"] == 110
    assert a.equity({"BTCUSDT": 100}, 0) == pytest.approx(1000 + 20 + 10 - (200 + 330) * (FEE + SLIP_MAJOR))


def test_carry_is_price_neutral_and_earns_funding():
    a = Account(9000)
    a.rebalance({}, 1 / 3, PX, 100, {}, 0)
    before = a.equity(PX, 100)
    assert a.spot == pytest.approx(30) and a.qty["BTCUSDT"] == pytest.approx(-30, rel=1e-3)
    assert a.costs == pytest.approx(3000 * (SPOT_FEE + SLIP_MAJOR + FEE + SLIP_MAJOR), rel=1e-2)
    assert a.equity({"BTCUSDT": 150}, 150) == pytest.approx(before, rel=1e-3)
    a.pay_funding("BTCUSDT", 0.001, 100)
    assert a.funding == pytest.approx(3, rel=1e-3)


def test_status_parts_sum_to_total():
    a = Account(9000)
    a.rebalance({"ETHUSDT": 0.2}, 1 / 3, PX, 100, {}, 0)
    a.pay_funding("BTCUSDT", 0.001, 100)
    now = {"BTCUSDT": 120.0, "ETHUSDT": 11.0}
    a.trade("ETHUSDT", -50, 11.0)           # часть прибыли зафиксирована
    equity = a.equity(now, 121)
    text = status_text(equity, {"peak": 20000}, [(s, q, a.entry[s]) for s, q in a.qty.items()], now, 121, a, 9000)
    parts = [float(x.split()[-1]) for x in text.splitlines()[3:7]]
    assert sum(parts) == pytest.approx(equity - 9000, abs=0.03)
    assert parts[1] == pytest.approx(a.spot * 21 + 50, abs=0.01)
    assert "short" in text and "+10.0%" in text and "-20.0%" in text
    assert "funding" not in status_text(100, {}, [("ETHUSDT", 1, 10)], now, 121, None, 9000)


def test_tradable_filters():
    base = {"contractType": "PERPETUAL", "quoteAsset": "USDT", "status": "TRADING", "underlyingType": "COIN",
            "deliveryDate": 4133404800000}
    info = {"symbols": [base | {"symbol": "AUSDT"}, base | {"symbol": "B", "underlyingType": "EQUITY"},
                        base | {"symbol": "C", "deliveryDate": DAY_MS}, base | {"symbol": "USDCUSDT"}]}
    assert tradable(info, 0) == ["AUSDT"]


def test_paper_restart_and_stop(tmp_path):
    async def go():
        path = tmp_path / "p.json"
        first = PaperExecutor(State(path), 1000)
        await first.start()
        await first.rebalance({"ETHUSDT": 0.5}, 0, PX, 100, {}, 0)
        again = PaperExecutor(State(path), 1)
        assert await again.held() == await first.held()
        assert await again.watch({"ETHUSDT": 10 * (1 - STOP) + 0.01}) == []
        assert "СТОП" in (await again.watch({"ETHUSDT": 10 * (1 - STOP)}))[0]
        assert await PaperExecutor(State(path), 1).held() == {}
    asyncio.run(go())


class FakeExchange:
    def __init__(self):
        self.pos, self.algo, self.lose_reply, self.reject_stop, self.orders = {}, [], False, False, 0
        self.leverage, self.halted = [], set()

    async def exchange_info(self):
        return {"symbols": [{"symbol": s, "status": "PENDING_TRADING" if s in self.halted else "TRADING", "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                                                      {"filterType": "LOT_SIZE", "stepSize": "0.001"}]} for s in PX]}

    async def signed(self, method, path, **p):
        if path == "positionSide/dual":
            return {"dualSidePosition": False}
        if path == "account":
            return {"totalMarginBalance": "1000"}
        if path == "positionRisk":
            return [{"symbol": s, "positionAmt": str(q)} for s, q in self.pos.items()]
        if path == "openAlgoOrders":
            return list(self.algo)
        if (method, path) == ("delete", "algoOrder"):
            self.algo = [a for a in self.algo if a["clientAlgoId"] != p["clientAlgoId"]]
        elif path == "algoOrder":
            if self.reject_stop:
                raise RuntimeError("отказ")
            self.algo.append(p)
        elif path == "leverage":
            self.leverage.append((p["symbol"], p["leverage"]))
        elif path == "order":
            self.orders += 1
            q = float(p["quantity"]) * (1 if p["side"] == "BUY" else -1)
            self.pos[p["symbol"]] = round(self.pos.get(p["symbol"], 0) + q, 6)
            if self.lose_reply:
                self.lose_reply = False
                raise TimeoutError("ответ потерян")
        return {}


def exchange(tmp_path):
    fake = FakeExchange()
    return fake, FuturesExecutor(fake, State(tmp_path / "x.json"))


def test_lost_reply_does_not_double_the_position(tmp_path):
    async def go():
        fake, ex = exchange(tmp_path)
        await ex.start()
        fake.lose_reply = True
        await ex.rebalance({"BTCUSDT": 0.5, "ETHUSDT": -0.5}, 0, PX, 100, {}, 0.0025)
        assert fake.pos == {"BTCUSDT": 5, "ETHUSDT": -50} and fake.orders == 2
        assert {a["symbol"]: (a["side"], a["triggerPrice"]) for a in fake.algo} == {
            "BTCUSDT": ("SELL", "70.0"), "ETHUSDT": ("BUY", "13.0")}
        await ex.rebalance({"ETHUSDT": -0.5}, 0, PX, 100, {}, 0.0025)
        assert [a["symbol"] for a in fake.algo] == ["ETHUSDT"] and fake.pos["BTCUSDT"] == 0
    asyncio.run(go())


def test_untradable_coin_is_skipped_and_leverage_set_once(tmp_path):
    async def go():
        fake, ex = exchange(tmp_path)
        await ex.start()
        fake.halted = {"ETHUSDT"}               # статус сменился уже после запуска
        for weight in (0.5, 0.8):
            await ex.rebalance({"BTCUSDT": weight, "ETHUSDT": 0.5}, 0, PX, 100, {}, 0)
        assert fake.pos == {"BTCUSDT": 8} and fake.orders == 2
        assert fake.leverage == [("BTCUSDT", 5)]
    asyncio.run(go())


def test_position_without_stop_is_closed_and_foreign_account_refused(tmp_path):
    async def go():
        fake, ex = exchange(tmp_path)
        await ex.start()
        fake.reject_stop = True
        await ex.rebalance({"BTCUSDT": 0.5}, 0, PX, 100, {}, 0)
        assert fake.pos["BTCUSDT"] == 0
        other = FakeExchange()
        other.pos["BTCUSDT"] = 1
        with pytest.raises(RuntimeError):
            await FuturesExecutor(other, State(tmp_path / "y.json")).start()
    asyncio.run(go())
