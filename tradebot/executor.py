"""Исполнение портфеля: PaperExecutor (виртуальный счёт) и FuturesExecutor (testnet/live)."""
from __future__ import annotations

import json
import logging
import time
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

from tradebot.account import BTC, STOP, Account, Rules, plan, spot_delta
from tradebot.spot_leg import MIN_ORDER, SpotLeg

logger = logging.getLogger(__name__)
LEVERAGE = 5            # лимит биржи на монету, не размер позиции; с запасом больше MAX_GROSS


class State:
    """JSON на диске, запись атомарная."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        tmp.replace(self.path)


class PaperExecutor:
    carry_supported = True

    def __init__(self, state: State, equity0: float) -> None:
        self.state = state
        self.account = Account(**state.data["account"]) if "account" in state.data else Account(equity0)

    def _save(self) -> None:
        self.state.data["account"] = self.account.to_dict()
        self.state.save()

    async def start(self) -> None:
        self._save()

    async def equity(self, prices: dict[str, float], spot: float) -> float:
        return self.account.equity(prices, spot)

    async def held(self) -> dict[str, float]:
        return dict(self.account.qty)

    async def flat(self) -> bool:
        return not self.account.qty and not self.account.spot

    async def positions(self) -> list[tuple[str, float, float]]:
        """(символ, количество со знаком, средняя цена входа)."""
        return [(s, q, self.account.entry[s]) for s, q in self.account.qty.items()]

    def settle_funding(self, feed: Any, prices: dict[str, float], until_ms: int) -> None:
        """Начисления с прошлого раза. Вызывать ДО ребаланса: количество ещё прежнее."""
        since = self.state.data.get("funding_ms", until_ms)
        for s in list(self.account.qty):
            if s in prices:
                self.account.pay_funding(s, feed.rate_since(s, since, until_ms), prices[s])
        self.state.data["funding_ms"] = until_ms
        self._save()

    async def rebalance(self, weights: dict[str, float], carry: float, prices: dict[str, float], spot: float,
                        rules: dict[str, Rules], band: float) -> int:
        orders = self.account.rebalance(weights, carry, prices, spot, rules, band)
        self._save()
        return len(orders)

    async def watch(self, prices: dict[str, float]) -> list[str]:
        events = []
        for s, q in list(self.account.qty.items()):
            if s == BTC or s not in prices:
                continue
            stop = self.account.stop_price(s)
            if prices[s] <= stop if q > 0 else prices[s] >= stop:
                self.account.trade(s, -q, prices[s])
                events.append(f"СТОП {s} @ {prices[s]:g}")
        if events:
            self._save()
        return events

    async def flatten(self, prices: dict[str, float], spot: float) -> None:
        self.account.flatten(prices, spot)
        self._save()


class FuturesExecutor:
    """Фьючерсы в режиме One-way и, если задан SPOT_BUDGET, спот BTC под шорт (см. spot_leg).

    Аварийные стопы стоят на бирже. Бот управляет всем фьючерсным счётом, поэтому
    при первом запуске счёт должен быть без позиций.
    """

    def __init__(self, rest: Any, state: State, spot_budget: float = 0.0) -> None:
        self.spot = SpotLeg(rest, state, spot_budget)
        self.rest, self.state, self.ticks, self.open = rest, state, {}, set()

    async def start(self) -> None:
        if (await self.rest.signed("get", "positionSide/dual"))["dualSidePosition"]:
            raise RuntimeError("Нужен One-way режим позиций; переключите его в настройках Binance")
        await self._load_symbols()
        if not self.state.data.get("owned"):
            if await self.held():
                raise RuntimeError("На фьючерсном счёте уже есть позиции. Закройте их или дайте боту отдельный счёт")
            self.state.data["owned"] = True
            self.state.save()
        await self.spot.start()

    @property
    def carry_supported(self) -> bool:
        return self.spot.active

    async def _margin(self) -> float:
        return float((await self.rest.signed("get", "account"))["totalMarginBalance"])

    async def _load_symbols(self) -> None:
        """Справочник биржи, где стоят ордера: у демо список торгуемых монет короче, чем у основной."""
        symbols = (await self.rest.exchange_info())["symbols"]
        for s in symbols:
            f = {x["filterType"]: x for x in s["filters"]}
            self.ticks[s["symbol"]] = (f["PRICE_FILTER"]["tickSize"], f["LOT_SIZE"]["stepSize"])
        self.open = {s["symbol"] for s in symbols if s["status"] == "TRADING"}

    async def _set_leverage(self, symbol: str) -> None:
        """Один раз на монету: при плече 20x по умолчанию биржа может отказать с кодом -2027."""
        done = self.state.data.setdefault("leverage", {})
        if done.get(symbol) != LEVERAGE:
            await self.rest.signed("post", "leverage", symbol=symbol, leverage=LEVERAGE)
            done[symbol] = LEVERAGE
            self.state.save()

    async def equity(self, prices: dict[str, float], spot: float) -> float:
        return await self._margin() + self.spot.value(spot)

    async def flat(self) -> bool:
        return self.spot.flat and not await self.held()

    async def held(self) -> dict[str, float]:
        rows = await self.rest.signed("get", "positionRisk")
        return {r["symbol"]: float(r["positionAmt"]) for r in rows if float(r["positionAmt"])}

    async def positions(self) -> list[tuple[str, float, float]]:
        rows = await self.rest.signed("get", "positionRisk")
        return [(r["symbol"], float(r["positionAmt"]), float(r["entryPrice"])) for r in rows if float(r["positionAmt"])]

    def settle_funding(self, feed: Any, prices: dict[str, float], until_ms: int) -> None:
        """Биржа начисляет funding сама."""

    @staticmethod
    def _text(value: float, step: str) -> str:
        unit = Decimal(step).normalize()
        return format((Decimal(str(abs(value))) / unit).to_integral_value(ROUND_DOWN) * unit, "f")

    async def _market(self, symbol: str, delta: float, reduce: bool) -> None:
        extra = {"reduceOnly": "true"} if reduce else {}
        await self.rest.signed("post", "order", symbol=symbol, side="BUY" if delta > 0 else "SELL",
                               type="MARKET", quantity=self._text(delta, self.ticks[symbol][1]), **extra)

    async def rebalance(self, weights: dict[str, float], carry: float, prices: dict[str, float], spot: float,
                        rules: dict[str, Rules], band: float) -> int:
        """До трёх проходов: каждый заново читает позиции, поэтому потерянный ответ не удвоит ордер.

        Сначала спот, потом шорт под фактически купленное, потом сверка двух ног.
        """
        await self._load_symbols()
        skipped = sorted(s for s, w in weights.items() if s not in self.open and abs(w) >= band)
        if skipped:
            logger.warning("Нет торгов на этой бирже, пропускаю: %s", ", ".join(skipped))
        equity, sent, trend = await self.equity(prices, spot), 0, weights.get(BTC, 0.0)
        if self.spot.active:
            await self.spot.settle()
            delta = spot_delta(self.spot.target(carry, equity, spot), self.spot.btc, spot)
            if delta:
                sent += await self.spot.trade(delta, spot)
            if self.spot.btc * spot >= MIN_ORDER:
                weights = {**weights, BTC: trend - self.spot.btc * prices[BTC] / equity}
        for _ in range(3):
            targets = {s: w for s, w in weights.items() if s in self.open}
            orders = plan(targets, await self.held(), prices, equity, rules, band)
            if not orders:
                break
            failed = 0
            for symbol, delta, reduce in orders:
                try:
                    if not reduce:
                        await self._set_leverage(symbol)
                    await self._market(symbol, delta, reduce)
                    sent += 1
                except Exception as exc:
                    failed += 1
                    logger.error("%s: ордер не принят: %s", symbol, exc)
            if not failed:
                break
        held = await self.held()
        balanced = True
        if self.spot.active:
            step = float(self.ticks[BTC][1])
            slack = 1.5 * max(band * equity, rules.get(BTC, Rules()).min_notional, step * prices[BTC])
            balanced = await self._match_legs(trend * equity / prices[BTC], held.get(BTC, 0.0), prices[BTC], spot, slack)
        await self.protect(prices)
        self.state.data["btc_futures"] = held.get(BTC, 0.0)
        self.state.save()
        if not balanced:
            raise RuntimeError("шорт BTC больше нужного и не уменьшился, повторю ребаланс")
        return sent

    async def _match_legs(self, trend_qty: float, held: float, price: float, spot: float, slack: float) -> bool:
        """Спот без шорта сразу продаём. False: лишним оказался шорт."""
        extra = self.spot.btc - (trend_qty - held)
        if extra * price > slack and self.spot.btc * spot >= MIN_ORDER:
            logger.error("Шорт BTC меньше спота на %.5f BTC, продаю лишний спот", extra)
            await self.spot.trade(-min(extra, self.spot.btc), spot)
        return extra * price >= -slack

    async def protect(self, prices: dict[str, float]) -> None:
        """Ровно один свежий стоп на позицию; без стопа позиция закрывается."""
        rows = await self.rest.signed("get", "openAlgoOrders")
        rows = rows.get("orders", []) if isinstance(rows, dict) else rows
        for r in rows:
            if str(r.get("clientAlgoId", "")).startswith("tbP"):
                await self.rest.signed("delete", "algoOrder", clientAlgoId=r["clientAlgoId"])
        stamp = int(time.time())
        for symbol, q in (await self.held()).items():
            if symbol == BTC and q < 0 and self.spot.btc * prices[BTC] >= MIN_ORDER:
                continue        # шорт закрыт спотом: стоп оставил бы спот без пары
            stop = prices[symbol] * (1 - STOP if q > 0 else 1 + STOP)
            try:
                await self.rest.signed("post", "algoOrder", algoType="CONDITIONAL", symbol=symbol,
                                       side="SELL" if q > 0 else "BUY", type="STOP_MARKET",
                                       triggerPrice=self._text(stop, self.ticks[symbol][0]), closePosition="true",
                                       workingType="MARK_PRICE", clientAlgoId=f"tbP{stamp}{symbol}"[:36])
            except Exception:
                logger.exception("%s: стоп не поставлен, закрываю позицию", symbol)
                await self._market(symbol, -q, True)

    async def watch(self, prices: dict[str, float]) -> list[str]:
        """Две ноги связки разошлись между ребалансами: вернуть их на место внеочередным ребалансом."""
        if not self.spot.active:
            return []
        events, reason = [], "ордер на споте прояснился с задержкой" if await self.spot.settle() else ""
        expected = self.state.data.get("btc_futures")
        if not self.spot.flat:
            held = await self.held()
            if not reason and expected is not None and abs(held.get(BTC, 0.0) - expected) > 0.1 * self.spot.btc:
                reason = "позиция BTC на фьючерсах изменилась без участия бота"
            events += await self._margin_warning(sum(abs(q) * prices.get(s, 0.0) for s, q in held.items()))
        if reason:
            self.state.data["day"] = 0
            self.state.save()
            events.append(f"Внеочередной ребаланс: {reason}")
        return events

    async def _margin_warning(self, gross: float) -> list[str]:
        """Не чаще раза в сутки. Рост BTC уводит деньги с фьючерсов на спот, обратно их переводит человек."""
        margin, today = await self._margin(), int(time.time() // 86400)
        if gross <= 3 * margin or self.state.data.get("margin_warned") == today:
            return []
        self.state.data["margin_warned"] = today
        self.state.save()
        need = gross / 2.5 - margin
        return [f"МАЛО МАРЖИ: позиций на {gross:.0f} USDT, а на фьючерсном кошельке {margin:.0f}. Переведите со спота "
                f"на фьючерсы около {need:.0f} USDT, уменьшите SPOT_BUDGET на ту же сумму и перезапустите бота"]

    async def flatten(self, prices: dict[str, float], spot: float) -> None:
        """Одна неудача не мешает закрыть остальное; недозакрытое повторяется на следующем цикле."""
        await self.spot.settle()
        for symbol, q in (await self.held()).items():
            try:
                await self._market(symbol, -q, True)
            except Exception as exc:
                logger.error("%s: не закрыта: %s", symbol, exc)
        if not self.spot.flat:
            await self.spot.trade(-self.spot.btc, spot)
        await self.protect(prices)
