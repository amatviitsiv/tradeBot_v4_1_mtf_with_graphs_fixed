"""Размер позиции и портфельные лимиты. Общий код для бектеста и живого бота."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class RiskLimits:
    risk_per_trade: float = 0.005   # доля счёта, теряемая на стопе
    max_positions: int = 5
    max_same_side: int = 4          # монеты ходят вместе: 4 лонга это почти одна ставка
    max_leverage: float = 2.0       # суммарный номинал / счёт


def size_position(equity: float, price: float, stop_distance: float, side: int, symbol: str,
                  opened: Iterable[tuple[str, int, float]], limits: RiskLimits) -> float:
    """Номинал новой позиции в USDT; 0 означает, что открывать нельзя."""
    opened = list(opened)
    if equity <= 0 or not stop_distance > 0 or any(s == symbol for s, _, _ in opened):
        return 0.0
    if len(opened) >= limits.max_positions:
        return 0.0
    if sum(d == side for _, d, _ in opened) >= limits.max_same_side:
        return 0.0
    notional = equity * limits.risk_per_trade / (stop_distance / price)
    room = equity * limits.max_leverage - sum(n for _, _, n in opened)
    return notional if notional <= room else 0.0
