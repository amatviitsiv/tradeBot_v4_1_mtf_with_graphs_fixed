"""Исполнение: PaperBroker (виртуальный счёт) и FuturesBroker (testnet/live)."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

from tradebot.features import HOUR_MS
from tradebot.simulator import MAKER, SLIPPAGE, TAKER
from tradebot.strategy import EXIT

logger = logging.getLogger(__name__)


@dataclass
class Position:
    symbol: str
    side: int
    qty: float
    entry: float
    atr: float
    opened_ms: int
    regime: str
    rule: str
    tag: str                # общий хвост client id: по нему узнаём только свои ордера
    confirmed: bool = False

    @property
    def stop(self) -> float:
        return self.entry - self.side * EXIT.sl * self.atr

    @property
    def target(self) -> float:
        return self.entry + self.side * EXIT.tp * self.atr

    @property
    def expires_ms(self) -> int:
        return self.opened_ms + EXIT.hours * HOUR_MS

    @property
    def notional(self) -> float:
        return self.qty * self.entry


class Store:
    """Состояние переживает перезапуск; запись атомарная."""

    def __init__(self, path: Path) -> None:
        self.path, self.positions, self.extra = path, {}, {}
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.positions = {k: Position(**v) for k, v in raw["positions"].items()}
            self.extra = raw["extra"]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"positions": {k: asdict(p) for k, p in self.positions.items()},
                                   "extra": self.extra}, indent=1), encoding="utf-8")
        tmp.replace(self.path)


def exit_on_range(p: Position, open_: float, high: float, low: float) -> tuple[float, str] | None:
    """Те же правила, что в бектесте: SL раньше TP, гэп через стоп исполняется по открытию."""
    if (low <= p.stop) if p.side > 0 else (high >= p.stop):
        return (min(p.stop, open_) if p.side > 0 else max(p.stop, open_)), "SL"
    if (high > p.target) if p.side > 0 else (low < p.target):
        return p.target, "TP"
    return None


class PaperBroker:
    def __init__(self, rest: Any, store: Store, equity0: float) -> None:
        self.rest, self.store = rest, store
        store.extra.setdefault("cash", equity0)

    async def start(self) -> None:
        """Доигрывает по 5m свечам то, что случилось, пока бот был выключен."""
        for p in list(self.store.positions.values()):
            since = max(p.opened_ms, self.store.extra.get("seen_ms", p.opened_ms))
            for k in await self.rest.klines_since(p.symbol, "5m", since // 300_000 * 300_000):
                if k[0] >= p.expires_ms:
                    await self._close(p, float(k[1]), "TIME", k[0])
                    break
                if hit := exit_on_range(p, float(k[1]), float(k[2]), float(k[3])):
                    await self._close(p, *hit, k[0])
                    break

    async def equity(self) -> float:
        return self.store.extra["cash"]

    async def open(self, p: Position, price: float) -> bool:
        p.entry, p.confirmed = price, True
        self.store.positions[p.symbol] = p
        self.store.save()
        return True

    async def on_price(self, symbol: str, price: float, now_ms: int) -> list[str]:
        self.store.extra["seen_ms"] = now_ms
        p = self.store.positions.get(symbol)
        if p is None:
            return []
        hit = exit_on_range(p, price, price, price)
        if hit is None and now_ms >= p.expires_ms:
            hit = (price, "TIME")
        return [await self._close(p, *hit, now_ms)] if hit else []

    async def sync(self, now_ms: int) -> list[str]:
        self.store.save()
        return []

    async def _close(self, p: Position, price: float, reason: str, now_ms: int) -> str:
        self.store.positions.pop(p.symbol)      # до await: тик не должен закрыть её дважды
        rows = await self.rest.funding(p.symbol, p.opened_ms)
        paid = sum(float(r["fundingRate"]) for r in rows if p.opened_ms < int(r["fundingTime"]) <= now_ms)
        cost = TAKER + SLIPPAGE + (MAKER if reason == "TP" else TAKER + SLIPPAGE)
        pnl = p.notional * (p.side * (price / p.entry - 1) - cost - p.side * paid)
        self.store.extra["cash"] += pnl
        self.store.save()
        return _closed(p, price, reason, pnl)


class FuturesBroker:
    """One-way режим. SL и TP стоят на бирже и работают, даже если бот упал."""

    def __init__(self, rest: Any, store: Store) -> None:
        self.rest, self.store, self.filters = rest, store, {}

    async def start(self) -> None:
        if (await self.rest.signed("get", "positionSide/dual"))["dualSidePosition"]:
            raise RuntimeError("Нужен One-way режим позиций; переключите его в настройках Binance")
        for s in (await self.rest.exchange_info())["symbols"]:
            self.filters[s["symbol"]] = {f["filterType"]: f for f in s["filters"]}
        await self.sync(int(time.time() * 1000))

    async def equity(self) -> float:
        rows = await self.rest.signed("get", "account")
        return float(rows["totalWalletBalance"])

    def _round(self, symbol: str, value: float, kind: str, field: str) -> str:
        step = Decimal(self.filters[symbol][kind][field]).normalize()
        return format((Decimal(str(value)) / step).to_integral_value(ROUND_DOWN) * step, "f")

    async def _amounts(self) -> dict[str, tuple[float, float]]:
        rows = await self.rest.signed("get", "positionRisk")
        return {r["symbol"]: (float(r["positionAmt"]), float(r["entryPrice"])) for r in rows}

    async def open(self, p: Position, price: float) -> bool:
        amounts = await self._amounts()
        if amounts.get(p.symbol, (0.0, 0.0))[0]:
            logger.warning("%s: на бирже уже есть чужая позиция, пропускаю", p.symbol)
            return False
        qty = self._round(p.symbol, p.qty, "MARKET_LOT_SIZE", "stepSize")
        minimum = float(self.filters[p.symbol].get("MIN_NOTIONAL", {}).get("notional", 5))
        if float(qty) < float(self.filters[p.symbol]["MARKET_LOT_SIZE"]["minQty"]) or float(qty) * price < minimum:
            logger.warning("%s: размер меньше минимального, пропускаю", p.symbol)
            return False
        p.entry = price
        self.store.positions[p.symbol] = p      # сначала запись, потом ордер
        self.store.save()
        try:
            await self.rest.signed("post", "order", symbol=p.symbol, side=_word(p.side), type="MARKET",
                                   quantity=qty, newClientOrderId=f"tbE{p.tag}")
        except Exception:
            # Ответ мог потеряться после исполнения: правду скажет sync.
            logger.exception("%s: ошибка входа, сверяюсь с биржей", p.symbol)
        await self.sync(int(time.time() * 1000))
        return p.symbol in self.store.positions

    async def on_price(self, symbol: str, price: float, now_ms: int) -> list[str]:
        return []

    async def sync(self, now_ms: int) -> list[str]:
        """Приводит состояние к бирже: подтверждает вход, держит SL/TP, закрывает по времени."""
        if not self.store.positions:
            return []
        amounts, events = await self._amounts(), []
        for p in list(self.store.positions.values()):
            amount, entry = amounts.get(p.symbol, (0.0, 0.0))
            if amount * p.side <= 0:
                if p.confirmed:
                    await self._cancel(p)
                    events.append(_closed(p, None, "SL/TP", await self._realized(p)))
                elif now_ms - p.opened_ms < 60_000:
                    continue                    # вход ещё может исполниться
                self.store.positions.pop(p.symbol)
                self.store.save()
                continue
            if not p.confirmed:
                p.qty, p.entry, p.confirmed = abs(amount), entry, True
                self.store.save()
            try:
                await self._protect(p)
                expired = now_ms >= p.expires_ms
            except Exception:
                logger.exception("%s: не удалось поставить защиту, закрываю позицию", p.symbol)
                expired = True
            if expired:
                await self._flatten(p, abs(amount))
                events.append(f"{p.symbol}: отправлено закрытие по рынку")
        return events

    async def _protect(self, p: Position) -> None:
        algo = await self.rest.signed("get", "openAlgoOrders", symbol=p.symbol)
        algo = algo.get("orders", []) if isinstance(algo, dict) else algo
        if not any(o.get("clientAlgoId") == f"tbS{p.tag}" for o in algo):
            await self.rest.signed(
                "post", "algoOrder", algoType="CONDITIONAL", symbol=p.symbol, side=_word(-p.side),
                type="STOP_MARKET", triggerPrice=self._round(p.symbol, p.stop, "PRICE_FILTER", "tickSize"),
                closePosition="true", workingType="CONTRACT_PRICE", clientAlgoId=f"tbS{p.tag}")
        orders = await self.rest.signed("get", "openOrders", symbol=p.symbol)
        if not any(o["clientOrderId"] == f"tbT{p.tag}" for o in orders):
            await self.rest.signed(
                "post", "order", symbol=p.symbol, side=_word(-p.side), type="LIMIT", timeInForce="GTC",
                quantity=self._round(p.symbol, p.qty, "LOT_SIZE", "stepSize"), reduceOnly="true",
                price=self._round(p.symbol, p.target, "PRICE_FILTER", "tickSize"),
                newClientOrderId=f"tbT{p.tag}")

    async def _flatten(self, p: Position, qty: float) -> None:
        """Стоп не снимаем, пока биржа не подтвердит нулевую позицию (это сделает sync)."""
        await self.rest.signed("post", "order", symbol=p.symbol, side=_word(-p.side), type="MARKET",
                               quantity=self._round(p.symbol, qty, "LOT_SIZE", "stepSize"), reduceOnly="true")

    async def _cancel(self, p: Position) -> None:
        for path, params in (("algoOrder", {"clientAlgoId": f"tbS{p.tag}"}),
                             ("order", {"symbol": p.symbol, "origClientOrderId": f"tbT{p.tag}"})):
            try:
                await self.rest.signed("delete", path, **params)
            except Exception as exc:            # исполненный ордер уже не отменить
                logger.info("%s: отмена %s: %s", p.symbol, path, exc)

    async def _realized(self, p: Position) -> float:
        rows = await self.rest.signed("get", "income", symbol=p.symbol, startTime=p.opened_ms, limit=1000)
        return sum(float(r["income"]) for r in rows
                   if r["incomeType"] in {"REALIZED_PNL", "COMMISSION", "FUNDING_FEE"})


def _word(side: int) -> str:
    return "BUY" if side > 0 else "SELL"


def _closed(p: Position, price: float | None, reason: str, pnl: float) -> str:
    at = "" if price is None else f" @ {price:g}"
    return f"ЗАКРЫТО {p.symbol} {_word(p.side)} {reason}{at} PnL {pnl:+.2f} USDT ({p.rule}, {p.regime})"
