"""Trades and ratios of a run, from its fills and settlements (card P5-6). Pure: no files."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from trading.core.events import FillEvent
from trading.core.types import BrokerName, InstrumentId, Side, StrategyId
from trading.storage.sqlite import Settlement

TRADING_DAYS_A_YEAR = 252
_ZERO = Decimal(0)


@dataclass(frozen=True)
class Trade:
    """From flat to flat, for one strategy in one contract at one broker."""

    strategy_id: StrategyId
    broker: BrokerName
    instrument_id: InstrumentId
    side: Side  # of the fill that opened it
    units: int  # all that was opened
    entry_price: Decimal  # the average
    exit_price: Decimal | None  # the average of what has been closed
    opened: datetime
    closed: datetime | None
    how_closed: str | None  # "order" or "settlement"
    entry_order_id: str
    exit_order_id: str | None  # of the fill that made it flat
    gross: Decimal  # sold less bought, before costs
    costs: Decimal

    @property
    def net(self) -> Decimal:
        return self.gross - self.costs

    def points(self, money: Decimal) -> Decimal:
        """Premium points per unit, which is the points of one lot whatever was traded."""
        return money / self.units


@dataclass
class _Holding:
    side: Side
    opened: datetime
    entry_order_id: str
    held: int = 0
    units: int = 0
    closed_units: int = 0
    entry_value: Decimal = _ZERO
    exit_value: Decimal = _ZERO
    costs: Decimal = _ZERO


_Key = tuple[StrategyId, BrokerName, InstrumentId]


def _trade(
    key: _Key, holding: _Holding, closed: datetime | None, how: str | None, order_id: str | None
) -> Trade:
    # What is still held has no result, so only what was bought and sold is counted.
    entry = holding.entry_value / holding.units
    done = holding.closed_units
    gross = holding.exit_value - entry * done
    if holding.side is Side.SELL:
        gross = -gross
    return Trade(
        strategy_id=key[0],
        broker=key[1],
        instrument_id=key[2],
        side=holding.side,
        units=holding.units,
        entry_price=entry,
        exit_price=holding.exit_value / done if done else None,
        opened=holding.opened,
        closed=closed,
        how_closed=how,
        entry_order_id=holding.entry_order_id,
        exit_order_id=order_id,
        gross=gross,
        costs=holding.costs,
    )


def build_trades(
    fills: Sequence[FillEvent], settlements: Sequence[Settlement]
) -> tuple[tuple[Trade, ...], tuple[Trade, ...]]:
    """The closed trades, in the order they closed, and those still open.

    A fill that goes through zero closes one trade and opens another, its costs shared by
    quantity. A settlement closes all that is held.
    """
    events: list[FillEvent | Settlement] = [*fills, *settlements]
    events.sort(key=lambda event: event.ts)  # stable: the stored order holds within one time
    held: dict[_Key, _Holding] = {}
    closed: list[Trade] = []
    for event in events:
        key = (event.strategy_id, event.broker, event.instrument_id)
        holding = held.get(key)
        if isinstance(event, Settlement):
            if holding is not None:
                holding.exit_value += event.price * holding.held
                holding.closed_units += holding.held
                holding.costs += event.fees
                closed.append(_trade(key, holding, event.ts, "settlement", None))
                del held[key]
            continue
        quantity, fees = event.quantity, event.fees
        if holding is not None and holding.side is not event.side:
            closing = min(quantity, holding.held)
            share = fees * closing / quantity
            holding.exit_value += event.price * closing
            holding.closed_units += closing
            holding.held -= closing
            holding.costs += share
            quantity -= closing
            fees -= share
            if holding.held == 0:
                closed.append(_trade(key, holding, event.ts, "order", event.order_id))
                del held[key]
                holding = None
        if quantity:
            if holding is None:
                holding = held[key] = _Holding(event.side, event.ts, event.order_id)
            holding.held += quantity
            holding.units += quantity
            holding.entry_value += event.price * quantity
            holding.costs += fees
    still_open = tuple(_trade(key, holding, None, None, None) for key, holding in held.items())
    return tuple(closed), still_open


@dataclass(frozen=True)
class Summary:
    """A ratio is None where there is nothing to divide by."""

    total: Decimal
    equity: tuple[Decimal, ...]  # after each day
    drawdown: tuple[Decimal, ...]  # below the highest equity so far
    max_drawdown: Decimal
    max_drawdown_percent: Decimal  # of that highest equity
    sharpe: Decimal | None
    sortino: Decimal | None


def summary(daily: Sequence[Decimal], capital: Decimal) -> Summary:
    """From the PnL of every trading day, days without a trade included. Annualised over 252
    days, with no risk-free rate and no compounding: every return is on the starting capital.
    """
    equity: list[Decimal] = []
    drawdown: list[Decimal] = []
    value = peak = capital
    worst = worst_percent = _ZERO
    for pnl in daily:
        value += pnl
        peak = max(peak, value)
        equity.append(value)
        drawdown.append(peak - value)
        worst = max(worst, peak - value)
        worst_percent = max(worst_percent, (peak - value) * 100 / peak)
    sharpe = sortino = None
    count = len(daily)
    if count > 1:
        returns = [pnl / capital for pnl in daily]
        mean = sum(returns, _ZERO) / count
        year = Decimal(TRADING_DAYS_A_YEAR).sqrt()
        spread = (sum(((r - mean) ** 2 for r in returns), _ZERO) / (count - 1)).sqrt()
        downside = (sum((min(r, _ZERO) ** 2 for r in returns), _ZERO) / count).sqrt()
        sharpe = mean / spread * year if spread else None
        sortino = mean / downside * year if downside else None
    return Summary(
        total=sum(daily, _ZERO),
        equity=tuple(equity),
        drawdown=tuple(drawdown),
        max_drawdown=worst,
        max_drawdown_percent=worst_percent,
        sharpe=sharpe,
        sortino=sortino,
    )


def by_period(daily: Mapping[date, Decimal], pattern: str) -> dict[str, Decimal]:
    """The daily PnL added up by a date format, such as "%Y-%m", oldest first."""
    totals: dict[str, Decimal] = {}
    for day in sorted(daily):
        name = day.strftime(pattern)
        totals[name] = totals.get(name, _ZERO) + daily[day]
    return totals
