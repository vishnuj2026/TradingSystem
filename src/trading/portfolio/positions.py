"""Positions from fills (spec 5.13, card P5-5): average cost, signed units, net of fees.

One holding per (instrument_id, broker, strategy_id). Nothing here reads a price or a clock; the
day is that of the fills, or the one it is rolled to.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from trading.core.clock import EXCHANGE_TZ
from trading.core.errors import SafeMessageError
from trading.core.events import FillEvent
from trading.core.types import BrokerName, InstrumentId, Side, StrategyId
from trading.storage.sqlite import Settlement

_ZERO = Decimal(0)


class PortfolioError(SafeMessageError):
    """A fill or a question the bookkeeping cannot take. The message carries no data."""


@dataclass(frozen=True, slots=True)
class Holding:
    instrument_id: InstrumentId
    broker: BrokerName
    strategy_id: StrategyId
    quantity: int = 0  # units, positive long and negative short
    avg_price: Decimal = _ZERO  # of the units held; zero when flat
    realised_pnl: Decimal = _ZERO  # since the first fill, net of every fee
    day_realised: Decimal = _ZERO  # the part of it made today
    open_quantity: int = 0  # held when the day began
    open_price: Decimal = _ZERO  # its average price then


def traded(holding: Holding, fill: FillEvent) -> Holding:
    """The holding after one fill. Fees are taken from the realised result at once."""
    change = fill.quantity if fill.side is Side.BUY else -fill.quantity
    held, average = holding.quantity, holding.avg_price
    quantity = held + change
    closed = min(abs(held), abs(change)) if held * change < 0 else 0
    result = (fill.price - average) * closed * (1 if held > 0 else -1) - fill.fees
    if held * change >= 0:  # opening or adding
        average = (average * abs(held) + fill.price * abs(change)) / abs(quantity)
    elif quantity * held < 0:  # through flat: what is left was opened by this fill
        average = fill.price
    elif quantity == 0:
        average = _ZERO
    return replace(
        holding,
        quantity=quantity,
        avg_price=average,
        realised_pnl=holding.realised_pnl + result,
        day_realised=holding.day_realised + result,
    )


class Book:
    def __init__(self) -> None:
        self.day: date | None = None
        self._holdings: dict[tuple[InstrumentId, BrokerName, StrategyId], Holding] = {}
        self._fills: set[tuple[BrokerName, str]] = set()  # grows with the fills only

    def roll_to(self, day: date) -> None:
        """Start a new day: what is held now is what the day began with. Never goes back."""
        if self.day is not None and day <= self.day:
            return
        self.day = day
        for key, each in self._holdings.items():
            self._holdings[key] = replace(
                each,
                day_realised=_ZERO,
                open_quantity=each.quantity,
                open_price=each.avg_price,
            )

    def has(self, fill: FillEvent) -> bool:
        """A fill id is the broker's, so it is unique for one broker."""
        return (fill.broker, fill.fill_id) in self._fills

    def apply(self, fill: FillEvent) -> None:
        """A fill already taken changes nothing."""
        if fill.quantity <= 0 or fill.price <= 0:
            raise PortfolioError("a fill needs a quantity and a price above zero")
        if self.has(fill):
            return
        self.roll_to(fill.ts.astimezone(EXCHANGE_TZ).date())
        key = (fill.instrument_id, fill.broker, fill.strategy_id)
        holding = self._holdings.get(key) or Holding(*key)
        self._holdings[key] = traded(holding, fill)
        self._fills.add((fill.broker, fill.fill_id))

    def settle(self, settlement: Settlement) -> None:
        """The holding of an expired contract closes. Not a fill: the price may be zero. One
        already flat, or not held, is left as it is.
        """
        if settlement.price < 0:
            raise PortfolioError("a settlement price cannot be below zero")
        self.roll_to(settlement.ts.astimezone(EXCHANGE_TZ).date())
        key = (settlement.instrument_id, settlement.broker, settlement.strategy_id)
        holding = self._holdings.get(key)
        if holding is None or not holding.quantity:
            return
        result = (settlement.price - holding.avg_price) * holding.quantity - settlement.fees
        self._holdings[key] = replace(
            holding,
            quantity=0,
            avg_price=_ZERO,
            realised_pnl=holding.realised_pnl + result,
            day_realised=holding.day_realised + result,
        )

    def holdings(self) -> Sequence[Holding]:
        """All of them, flat ones too, in a fixed order."""
        return tuple(self._holdings[key] for key in sorted(self._holdings))
