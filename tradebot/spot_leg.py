"""Спот BTC на бирже: покупка и продажа под шорт фьючерса.

Бот ведёт свой учёт: тратит не больше SPOT_BUDGET и продаёт только купленное им самим.
Остальные монеты на спот-кошельке он не трогает. Между кошельками деньги не переводит.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from decimal import ROUND_DOWN, Decimal
from typing import Any

from tradebot.account import BTC

logger = logging.getLogger(__name__)
STEP = Decimal("0.00001")
MIN_ORDER = 5.0             # минимальный ордер биржи, USDT
MIN_SPOT = 200.0            # меньшую связку не открываем: шорт BTC на фьючерсах не округлить достаточно точно
DUST = 0.00015              # BTC, остаток, который уже не продать
SETTLE_TRIES, SETTLE_PAUSE = 6, 0.5
LOST_AFTER = 60             # сек: позже этого неизвестный бирже ордер уже не появится
UNKNOWN = {-1000, -1001, -1006, -1007}      # коды, при которых ордер мог исполниться


class SpotLeg:
    def __init__(self, rest: Any, state: Any, budget: float) -> None:
        self.rest, self.state, self.budget = rest, state, max(0.0, budget)

    @property
    def book(self) -> dict[str, Any]:
        return self.state.data.get("spot") or {"btc": 0.0, "spent": 0.0, "budget": 0.0, "pending": None}

    @property
    def btc(self) -> float:
        return self.book["btc"]

    @property
    def active(self) -> bool:
        b = self.book
        return bool(b["budget"] > 0 or b["btc"] > DUST or b["pending"])

    @property
    def flat(self) -> bool:
        return self.btc <= DUST and not self.book["pending"]

    def value(self, price: float) -> float:
        """Бюджет плюс результат спота; остальной кошелёк в счёт бота не входит."""
        b = self.book
        return b["budget"] - b["spent"] + b["btc"] * price

    async def _free(self) -> dict[str, float]:
        rows = (await self.rest.signed_spot("get", "account"))["balances"]
        return {r["asset"]: float(r["free"]) for r in rows}

    async def start(self) -> None:
        book = dict(self.book)
        if not (self.budget or self.active):
            return
        if self.budget != book["budget"]:
            # Ввод или вывод денег не прибыль и не убыток: максимум счёта сдвигаем вместе с бюджетом.
            if "peak" in self.state.data:
                self.state.data["peak"] += self.budget - book["budget"]
            book["budget"] = self.budget
        self.state.data["spot"] = book
        self.state.save()
        await self.settle()
        free = await self._free()
        if free.get("BTC", 0.0) < self.btc * 0.99 - DUST:
            raise RuntimeError(f"На споте свободно {free.get('BTC', 0.0):.5f} BTC, а бот купил {self.btc:.5f}. "
                               "Верните BTC на спот-кошелёк")
        cash = self.budget - self.book["spent"]
        if free.get("USDT", 0.0) < cash * 0.99:
            logger.warning("На споте свободно %.2f USDT, меньше SPOT_BUDGET; куплю на сколько хватит",
                           free.get("USDT", 0.0))

    def target(self, carry: float, equity: float, price: float) -> float:
        """Сколько BTC держать: доля счёта, но не больше выделенных денег."""
        usdt = min(carry * equity, self.value(price) * 0.995) if self.book["budget"] > 0 else 0.0
        return usdt / price if usdt >= MIN_SPOT else 0.0

    async def trade(self, delta: float, price: float) -> bool:
        """Рыночный ордер. Запись о нём попадает на диск ДО отправки, учёт идёт по фактическим сделкам."""
        if self.book["pending"]:
            return False
        free = await self._free()
        limit = free.get("USDT", 0.0) / price / 1.003 if delta > 0 else min(free.get("BTC", 0.0), self.btc)
        qty = (Decimal(str(min(abs(delta), limit))) / STEP).to_integral_value(ROUND_DOWN) * STEP
        if float(qty) * price < MIN_ORDER:
            return False
        order_id = f"tbS{uuid.uuid4().hex[:24]}"
        self._pending({"id": order_id, "t": time.time()})
        try:
            await self.rest.signed_spot("post", "order", symbol=BTC, side="BUY" if delta > 0 else "SELL",
                                        type="MARKET", quantity=format(qty, "f"), newClientOrderId=order_id)
        except Exception as exc:
            logger.error("Спот BTC: %s", exc)
            code, status = getattr(exc, "code", None), getattr(exc, "status_code", 500)
            if code is not None and code not in UNKNOWN and status < 500:
                self._pending(None)         # явный отказ: ордера точно нет
                return False
        for _ in range(SETTLE_TRIES):
            if await self.settle():
                return True
            await asyncio.sleep(SETTLE_PAUSE)
        logger.error("Спот BTC: судьба ордера %s неизвестна, проверю позже", order_id)
        return False

    def _pending(self, value: dict[str, Any] | None) -> None:
        self.state.data["spot"] = {**self.book, "pending": value}
        self.state.save()

    async def settle(self) -> bool:
        """Узнать судьбу отправленного ордера. True: вопрос закрыт и учёт обновлён."""
        pending = self.book["pending"]
        if not pending:
            return False
        try:
            order = await self.rest.signed_spot("get", "order", symbol=BTC, origClientOrderId=pending["id"])
            if order["status"] in {"NEW", "PENDING_NEW", "PARTIALLY_FILLED"}:
                return False
            done = float(order["executedQty"])
            fills = (await self.rest.signed_spot("get", "myTrades", symbol=BTC, orderId=order["orderId"])
                     if done else [])
        except Exception as exc:
            if getattr(exc, "code", None) == -2013 and time.time() - pending["t"] > LOST_AFTER:
                self._pending(None)
                return True
            return False
        if sum(float(f["qty"]) for f in fills) < done * (1 - 1e-9):
            return False                    # сделки ещё не все видны
        btc, spent = self.btc, self.book["spent"]
        for f in fills:
            sign = 1 if f["isBuyer"] else -1
            btc += sign * float(f["qty"]) - (float(f["commission"]) if f["commissionAsset"] == "BTC" else 0.0)
            spent += sign * float(f["quoteQty"]) + (float(f["commission"]) if f["commissionAsset"] == "USDT" else 0.0)
        self.state.data["spot"] = {**self.book, "btc": max(btc, 0.0), "spent": spent, "pending": None}
        self.state.save()
        return True
