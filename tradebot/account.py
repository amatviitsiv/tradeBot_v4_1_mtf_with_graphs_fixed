"""Виртуальный счёт портфеля и планирование ордеров (общее для прогона, paper и биржи)."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

FEE, SPOT_FEE = 0.0005, 0.0010
SLIP_MAJOR, SLIP_ALT = 0.0002, 0.0005
MAJORS = {"BTCUSDT", "ETHUSDT", "SOLUSDT"}
BTC = "BTCUSDT"
STOP = 0.30             # аварийный стоп по монете: ход против позиции от последнего ребаланса
SPOT_BAND = 0.10        # спот-ногу трогаем, только если она ушла от цели больше чем на 10%


@dataclass(frozen=True)
class Rules:
    """Ограничения биржи по символу."""
    step: float = 1e-8
    min_notional: float = 5.0


def round_down(value: float, step: float) -> float:
    digits = max(0, -math.floor(math.log10(step) + 1e-9)) if step < 1 else 0
    return round(math.copysign(math.floor(abs(value) / step + 1e-9) * step, value), digits + 1)


def plan(targets: dict[str, float], held: dict[str, float], prices: dict[str, float], equity: float,
         rules: dict[str, Rules], band: float) -> list[tuple[str, float, bool]]:
    """Ордера (символ, количество со знаком, только_закрытие); сначала уменьшающие риск.

    band: сдвиги мельче этой доли счёта не торгуются, чтобы не кормить комиссии.
    """
    orders = []
    for s in sorted(set(targets) | set(held)):
        if s not in prices:
            continue
        px, rule, now = prices[s], rules.get(s, Rules()), held.get(s, 0.0)
        want = targets.get(s, 0.0) * equity / px
        if abs(want) * px < rule.min_notional:
            want = 0.0
        want = round_down(want, rule.step)
        if want == 0:
            if now:
                orders.append((s, -now, True))
            continue
        delta = round_down(want - now, rule.step)
        if abs(delta) * px >= max(rule.min_notional, band * equity):
            orders.append((s, delta, now * want > 0 and abs(want) < abs(now)))
    return sorted(orders, key=lambda o: not o[2])


def spot_delta(want: float, now: float, price: float) -> float:
    """На сколько BTC изменить спот; 0, если он и так близко к цели."""
    delta = want - now
    return delta if abs(delta) > SPOT_BAND * max(want, now) and abs(delta) * price >= 5 else 0.0


@dataclass
class Account:
    cash: float
    qty: dict[str, float] = field(default_factory=dict)     # фьючерсы
    entry: dict[str, float] = field(default_factory=dict)   # средняя цена
    ref: dict[str, float] = field(default_factory=dict)     # цена последнего ребаланса, база стопа
    spot: float = 0.0                                       # BTC на споте
    costs: float = 0.0
    funding: float = 0.0

    to_dict = asdict

    def equity(self, prices: dict[str, float], spot_price: float) -> float:
        return (self.cash + self.spot * spot_price
                + sum(q * (prices.get(s, self.ref[s]) - self.entry[s]) for s, q in self.qty.items()))

    def trade(self, symbol: str, delta: float, price: float) -> None:
        cost = abs(delta) * price * (FEE + (SLIP_MAJOR if symbol in MAJORS else SLIP_ALT))
        self.cash -= cost
        self.costs += cost
        now = self.qty.get(symbol, 0.0)
        after = now + delta
        if now * delta < 0:
            closed = min(abs(delta), abs(now)) * (1 if now > 0 else -1)
            self.cash += closed * (price - self.entry[symbol])
        if abs(after) * price < 1e-6:
            for table in (self.qty, self.entry, self.ref):
                table.pop(symbol, None)
            return
        if now * after <= 0:
            self.entry[symbol] = price
        elif abs(after) > abs(now):
            self.entry[symbol] = (now * self.entry[symbol] + delta * price) / after
        self.qty[symbol] = after
        self.ref.setdefault(symbol, price)

    def trade_spot(self, delta: float, price: float) -> None:
        cost = abs(delta) * price * (SPOT_FEE + SLIP_MAJOR)
        self.cash -= delta * price + cost
        self.costs += cost
        self.spot += delta

    def pay_funding(self, symbol: str, rate: float, price: float) -> None:
        paid = -self.qty.get(symbol, 0.0) * price * rate
        self.cash += paid
        self.funding += paid

    def stop_price(self, symbol: str) -> float:
        return self.ref[symbol] * (1 - STOP if self.qty[symbol] > 0 else 1 + STOP)

    def rebalance(self, weights: dict[str, float], carry: float, prices: dict[str, float], spot_price: float,
                  rules: dict[str, Rules], band: float) -> list[tuple[str, float, bool]]:
        """Спот и его шорт меняются вместе: шорт равен фактическому споту, а не цели."""
        equity = self.equity(prices, spot_price)
        delta = spot_delta(carry * equity / spot_price, self.spot, spot_price)
        if delta:
            self.trade_spot(delta, spot_price)
        total = dict(weights)
        if self.spot:
            total[BTC] = total.get(BTC, 0.0) - self.spot * prices[BTC] / equity
        orders = plan(total, self.qty, prices, equity, rules, band)
        for symbol, delta, _ in orders:
            self.trade(symbol, delta, prices[symbol])
        for symbol in self.qty:
            self.ref[symbol] = prices[symbol]
        return orders

    def flatten(self, prices: dict[str, float], spot_price: float) -> None:
        for symbol in list(self.qty):
            self.trade(symbol, -self.qty[symbol], prices.get(symbol, self.ref[symbol]))
        if self.spot:
            self.trade_spot(-self.spot, spot_price)
