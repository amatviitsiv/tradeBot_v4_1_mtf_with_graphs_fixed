"""Связка спот BTC + шорт на имитации биржи: главное, чтобы спот не оставался без шорта."""
import asyncio
import time

import pytest

from test_portfolio import PX, FakeExchange
from tradebot import spot_leg
from tradebot.executor import FuturesExecutor, State


class Refused(Exception):
    status_code = 400

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class Exchange(FakeExchange):
    """Цена BTC 100. На кошельке 600 USDT бота и 7 чужих BTC."""

    def __init__(self):
        super().__init__()
        self.wallet, self.spot_orders = {"BTC": 7.0, "USDT": 600.0}, {}
        self.spot_mode, self.refuse_btc, self.hidden = "ok", False, False

    async def signed(self, method, path, **p):
        if path == "order" and p["symbol"] == "BTCUSDT" and self.refuse_btc:
            raise Refused(-2019)
        return await super().signed(method, path, **p)

    async def signed_spot(self, method, path, **p):
        if path == "account":
            return {"balances": [{"asset": a, "free": str(v)} for a, v in self.wallet.items()]}
        if path == "myTrades":
            return [o["fill"] for o in self.spot_orders.values() if o["orderId"] == p["orderId"]]
        if method == "get":
            if self.hidden or p["origClientOrderId"] not in self.spot_orders:
                raise Refused(-2013)
            return self.spot_orders[p["origClientOrderId"]]
        if self.spot_mode == "refuse":
            raise Refused(-2010)
        if self.spot_mode == "never_arrived":
            raise TimeoutError("нет связи")
        q, buy = float(p["quantity"]), p["side"] == "BUY"
        fee = q * 0.001 if buy else q * 100 * 0.001
        self.wallet["BTC"] += q - fee if buy else -q
        self.wallet["USDT"] += -q * 100 if buy else q * 100 - fee
        assert self.wallet["USDT"] >= 0
        n = len(self.spot_orders) + 1
        self.spot_orders[p["newClientOrderId"]] = {"orderId": n, "status": "FILLED", "executedQty": str(q), "fill": {
            "qty": str(q), "quoteQty": str(q * 100), "isBuyer": buy, "commission": str(fee),
            "commissionAsset": "BTC" if buy else "USDT"}}
        if self.spot_mode == "lost_reply":
            raise TimeoutError("ответ потерян")
        return {}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(spot_leg, "SETTLE_PAUSE", 0)
    fake = Exchange()
    return fake, lambda budget=600: FuturesExecutor(fake, State(tmp_path / "s.json"), budget)


async def rebalance(ex, weights=None, carry=1 / 3):
    return await ex.rebalance(weights or {}, carry, PX, 100, {}, 0.0025)


@pytest.mark.parametrize("mode", ["ok", "lost_reply"])
def test_spot_is_hedged_and_wallet_of_the_owner_untouched(setup, mode):
    async def go():
        fake, make = setup
        ex = make()
        await ex.start()
        fake.spot_mode = mode
        assert await ex.equity(PX, 100) == pytest.approx(1600)
        await rebalance(ex, {"BTCUSDT": 0.1, "ETHUSDT": 0.2})
        assert len(fake.spot_orders) == 1
        assert ex.spot.btc == pytest.approx(1600 / 3 / 100, rel=0.002)
        assert fake.wallet["BTC"] - 7 == pytest.approx(ex.spot.btc)
        assert fake.pos["BTCUSDT"] == pytest.approx(1.6 - ex.spot.btc, abs=0.002)     # тренд минус спот
        assert {a["symbol"] for a in fake.algo} == {"ETHUSDT"}      # на хеджирующий шорт стопа нет
        assert await ex.equity(PX, 100) == pytest.approx(1600 - 0.54, abs=0.02)       # только комиссия
        again = make()                                               # перезапуск: ничего не докупаем
        await again.start()
        await rebalance(again, {"BTCUSDT": 0.1, "ETHUSDT": 0.2})
        assert len(fake.spot_orders) == 1 and await again.watch(PX) == []
        await again.flatten(PX, 100)
        assert await again.flat() and fake.wallet["BTC"] == pytest.approx(7, abs=1e-4)
    asyncio.run(go())


def test_spot_is_sold_back_when_the_short_is_refused(setup):
    async def go():
        fake, make = setup
        ex = make()
        await ex.start()
        fake.refuse_btc = True
        await rebalance(ex)
        assert ex.spot.flat and not fake.pos.get("BTCUSDT") and len(fake.spot_orders) == 2
    asyncio.run(go())


def test_refused_spot_order_leaves_no_short(setup):
    async def go():
        fake, make = setup
        ex = make()
        await ex.start()
        fake.spot_mode = "refuse"
        await rebalance(ex)
        assert not ex.spot.book["pending"] and not fake.pos.get("BTCUSDT")
    asyncio.run(go())


def test_late_fill_triggers_rebalance_that_opens_the_short(setup):
    async def go():
        fake, make = setup
        ex = make()
        await ex.start()
        fake.spot_mode, fake.hidden = "lost_reply", True
        await rebalance(ex)
        ex.state.data["day"] = 5
        assert ex.spot.book["pending"] and ex.spot.btc == 0 and await ex.watch(PX) == []
        await rebalance(ex)
        assert len(fake.spot_orders) == 1                           # пока судьба неизвестна, второй не шлём
        fake.hidden = False
        ex = make()                                                 # даже после перезапуска
        await ex.start()
        ex.state.data["day"] = 0
        await rebalance(ex)
        assert ex.spot.btc > 5 and fake.pos["BTCUSDT"] == pytest.approx(-ex.spot.btc, abs=0.002)
    asyncio.run(go())


def test_watch_reports_late_fill_and_lost_short(setup):
    async def go():
        fake, make = setup
        ex = make()
        await ex.start()
        fake.spot_mode, fake.hidden = "lost_reply", True
        await rebalance(ex)
        fake.hidden = False
        ex.state.data["day"] = 5
        assert "задержкой" in (await ex.watch(PX))[0] and ex.state.data["day"] == 0
        await rebalance(ex)
        fake.pos["BTCUSDT"] = 0                                     # шорт закрыли без бота
        assert "без участия" in (await ex.watch(PX))[0]
        await rebalance(ex)
        assert fake.pos["BTCUSDT"] < -5 and await ex.watch(PX) == []
    asyncio.run(go())


def test_order_that_never_arrived_is_forgotten_only_after_a_minute(setup):
    async def go():
        fake, make = setup
        ex = make()
        await ex.start()
        fake.spot_mode = "never_arrived"
        await rebalance(ex)
        assert ex.spot.book["pending"] and await ex.spot.settle() is False
        ex.spot.book["pending"]["t"] = time.time() - 61
        assert await ex.spot.settle() is True and ex.spot.flat
    asyncio.run(go())


def test_budget_change_is_not_profit_or_loss_and_zero_sells_spot(setup):
    async def go():
        fake, make = setup
        ex = make()
        ex.state.data["peak"] = 1000
        await ex.start()
        assert ex.state.data["peak"] == 1600
        await rebalance(ex)
        off = make(0)
        await off.start()
        assert off.state.data["peak"] == 1000
        assert await off.equity(PX, 100) == pytest.approx(1000, abs=1)
        await rebalance(off)
        assert off.spot.flat and fake.pos["BTCUSDT"] == 0
    asyncio.run(go())


def test_start_refuses_when_bought_btc_is_gone_and_zero_budget_never_calls_spot(setup):
    async def go():
        fake, make = setup
        plain = make(0)
        fake.signed_spot, real = None, fake.signed_spot
        await plain.start()
        await rebalance(plain, {"ETHUSDT": 0.2})
        fake.signed_spot = real
        ex = make()
        await ex.start()
        await rebalance(ex)
        fake.wallet["BTC"] = 1
        with pytest.raises(RuntimeError):
            await make().start()
    asyncio.run(go())


def test_drawdown_closes_both_legs_and_retries_until_flat(setup, tmp_path, monkeypatch):
    import live_runner

    async def go():
        fake, make = setup
        bot = live_runner.Bot(tmp_path / "bot.json")
        bot.executor = make()
        bot.state = bot.executor.state

        async def quotes():
            return PX, 100.0
        monkeypatch.setattr(bot, "quotes", quotes)
        await bot.executor.start()
        await rebalance(bot.executor)
        bot.state.data.update(peak=3000, day=1 << 60)
        fake.spot_mode = "refuse"                   # спот продаётся не с первого раза
        await bot.tick()
        assert bot.state.data["halted"] and fake.pos["BTCUSDT"] == 0 and not await bot.executor.flat()
        fake.spot_mode = "ok"
        await bot.tick()
        assert await bot.executor.flat()
    asyncio.run(go())


def test_margin_warning_once_a_day(setup):
    async def go():
        fake, make = setup
        ex = make()
        await ex.start()
        await rebalance(ex)
        assert await ex.watch(PX) == []
        high = {**PX, "BTCUSDT": 1000.0}
        assert "SPOT_BUDGET" in (await ex.watch(high))[0] and await ex.watch(high) == []
    asyncio.run(go())


def test_rebalance_report_goes_to_telegram(tmp_path, monkeypatch):
    import json

    import live_runner
    import telegram_notifier
    sent = []

    class Reply:
        status = 200
        __enter__ = lambda self: self
        __exit__ = lambda self, *a: None

    monkeypatch.setattr(telegram_notifier.urllib.request, "urlopen",
                        lambda r, timeout: sent.append(json.loads(r.data)) or Reply())

    async def go():
        bot = live_runner.Bot(tmp_path / "t.json")
        bot.tg.enabled, bot.tg.token, bot.tg.chat_id = True, "x", "1"

        async def targets(day):
            return {"ETHUSDT": 0.2}, {}

        async def quotes():
            return PX, 100.0
        monkeypatch.setattr(bot, "targets", targets)
        monkeypatch.setattr(bot, "quotes", quotes)
        await bot.rebalance(0)
        await bot.say("a < b")
        await bot.tg.send("x", "строка <&>\n" * 900)
    asyncio.run(go())
    print(sent[0]["text"])
    text = sent[0]["text"]
    assert sent[0]["parse_mode"] == "HTML" and "Ребаланс: ордеров 2" in text and "Из чего сложилось" in text
    table = text.split("<pre>")[1]
    assert "ETH " in table and max(map(len, table.splitlines())) <= 42
    assert "parse_mode" not in sent[1] and "a < b" in sent[1]["text"]
    assert len(sent[2]["text"].replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")) < 4096
