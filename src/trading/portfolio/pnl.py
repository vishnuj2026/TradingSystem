"""The portfolio (spec 5.13, card P5-5): the positions of Book, marked at the hub's prices.

Unrealised PnL uses the latest price of today: the last tick, or in a replay of stored bars the
close of the last closed 1m bar (decision 80). With no price of today it is zero.

day_pnl is what was realised today, plus the change in unrealised since the day's first mark, net
of fees (decision 113). For a position opened today that starts at zero. For one carried over it
starts at the first price of the day, which is stored so that a restart keeps it.

At expiry the composition root calls settle (decision 114): a settlement is not a fill.

The composition root subscribes on_fill, on_tick and on_bar, and calls restore() first.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent, FillEvent, TickEvent
from trading.core.interfaces import Clock, MarketDataView, PortfolioView
from trading.core.models import Position
from trading.core.types import BrokerName, InstrumentId, StrategyId, Timeframe
from trading.portfolio.positions import Book, Holding, PortfolioError
from trading.storage.sqlite import Settlement

_MINUTE = Timeframe("1m")
_ZERO = Decimal(0)

_log = logging.getLogger(__name__)


class FillStore(Protocol):
    def add_fill(self, fill: FillEvent) -> None: ...

    def fills(self) -> Sequence[FillEvent]:
        """In the order they were added."""

    def add_mark(self, day: date, instrument_id: InstrumentId, price: Decimal) -> None:
        """The first one of a day and instrument is kept."""

    def marks(self, day: date) -> Mapping[InstrumentId, Decimal]: ...

    def add_settlement(self, settlement: Settlement) -> None:
        """The first one of a holding is kept."""

    def settlements(self) -> Sequence[Settlement]: ...


class Portfolio(PortfolioView):
    def __init__(
        self,
        clock: Clock,
        market: MarketDataView,
        store: FillStore | None = None,
        on_leftover: Callable[[int], None] | None = None,
    ) -> None:
        """Without a store nothing is kept. `on_leftover` gets how many positions a new day, or
        a restart, found left from an earlier one.
        """
        self._clock = clock
        self._market = market
        self._store = store
        self._on_leftover = on_leftover
        self._book = Book()
        self._day: date | None = None
        self._marks: dict[InstrumentId, Decimal] = {}  # the first price of self._day
        # Contracts carried into self._day that still wait for its first price, so that a price
        # costs no walk of the holdings. Only a new day adds to what was carried.
        self._waiting: set[InstrumentId] = set()

    def restore(self) -> None:
        """Rebuild from the stored fills and settlements, in time order. Nothing is published."""
        if self._store is not None:
            settled = deque(sorted(self._store.settlements(), key=lambda s: s.ts))
            for fill in self._store.fills():
                while settled and settled[0].ts < fill.ts:
                    self._book.settle(settled.popleft())
                self._book.apply(fill)
            for settlement in settled:
                self._book.settle(settlement)
        self._roll()

    def on_fill(self, fill: FillEvent) -> None:
        self._roll()
        if self._book.has(fill):
            return
        # A carried position that trades before it was marked is marked now, at the price of
        # today that there is, or at this fill's.
        if self._unmarked(fill.instrument_id):
            price = self._price(fill.instrument_id)
            self._mark(fill.instrument_id, fill.price if price is None else price)
        self._book.apply(fill)
        # Memory first: it must hold what really traded even if the store fails, which stops
        # the run.
        if self._store is not None:
            self._store.add_fill(fill)

    def settle(
        self,
        instrument_id: InstrumentId,
        price: Decimal,
        ts: datetime,
        fees_for: Callable[[BrokerName, int], Decimal],
    ) -> int:
        """Close every holding of an expired contract at `price`, zero or above. `fees_for` gives
        the fees of one holding from its broker and signed units. Returns how many were closed.
        """
        if price < 0:
            raise PortfolioError("a settlement price cannot be below zero")
        self._roll()
        closed = [h for h in self._held(None) if h.instrument_id == instrument_id]
        if closed and self._unmarked(instrument_id):
            marked = self._price(instrument_id)
            self._mark(instrument_id, price if marked is None else marked)
        for holding in closed:
            settlement = Settlement(
                ts=ts,
                instrument_id=instrument_id,
                broker=holding.broker,
                strategy_id=holding.strategy_id,
                price=price,
                fees=fees_for(holding.broker, holding.quantity),
            )
            self._book.settle(settlement)
            if self._store is not None:
                self._store.add_settlement(settlement)
        return len(closed)

    def realised_total(self) -> Decimal:
        """Realised since the first fill, net of every fee."""
        return sum((h.realised_pnl for h in self._book.holdings()), _ZERO)

    def on_tick(self, tick: TickEvent) -> None:
        self._first_price(tick.instrument_id, tick.price, tick.ts)

    def on_bar(self, bar: BarEvent) -> None:
        if bar.timeframe == _MINUTE:
            self._first_price(bar.instrument_id, bar.close, bar.end_ts)

    def position(
        self, instrument_id: InstrumentId, strategy_id: StrategyId | None = None
    ) -> Position | None:
        """What is held of one contract; with no strategy, the total over them. None if nothing
        is. One contract at two brokers has no single position, and is not added up.
        """
        legs = [h for h in self._held(strategy_id) if h.instrument_id == instrument_id]
        if not legs:
            return None
        if len({h.broker for h in legs}) > 1:
            raise PortfolioError("the contract is held at more than one broker")
        positions = [self._position(h) for h in legs]
        if len(positions) == 1:
            return positions[0]
        quantity = sum(p.quantity for p in positions)
        # Average price of the side that the total is on.
        side = [p for p in positions if p.quantity * quantity > 0]
        units = sum(p.quantity for p in side)
        average = sum((p.avg_price * p.quantity for p in side), _ZERO) / units if units else _ZERO
        return Position(
            instrument_id=instrument_id,
            broker=legs[0].broker,
            strategy_id=strategy_id,
            quantity=quantity,
            avg_price=average,
            realised_pnl=sum((p.realised_pnl for p in positions), _ZERO),
            unrealised_pnl=sum((p.unrealised_pnl for p in positions), _ZERO),
        )

    def positions(self, strategy_id: StrategyId | None = None) -> Sequence[Position]:
        """The open ones, kept apart by contract, broker and strategy."""
        return tuple(self._position(h) for h in self._held(strategy_id))

    def leftovers(self) -> Sequence[Position]:
        """The open positions that were already open when the day began."""
        return tuple(self._position(h) for h in self._held(None) if h.open_quantity)

    def day_pnl(self, strategy_id: StrategyId | None = None) -> Decimal:
        self._roll()
        return sum(
            (
                h.day_realised + self._day_change(h)
                for h in self._book.holdings()
                if strategy_id is None or h.strategy_id == strategy_id
            ),
            _ZERO,
        )

    def _held(self, strategy_id: StrategyId | None) -> Sequence[Holding]:
        self._roll()
        return tuple(
            h
            for h in self._book.holdings()
            if h.quantity and (strategy_id is None or h.strategy_id == strategy_id)
        )

    def _position(self, holding: Holding) -> Position:
        price = self._price(holding.instrument_id)
        return Position(
            instrument_id=holding.instrument_id,
            broker=holding.broker,
            strategy_id=holding.strategy_id,
            quantity=holding.quantity,
            avg_price=holding.avg_price,
            realised_pnl=holding.realised_pnl,
            unrealised_pnl=_unrealised(holding, price),
        )

    def _day_change(self, holding: Holding) -> Decimal:
        """Unrealised now, less what it was at the day's first mark."""
        price = self._price(holding.instrument_id)
        if holding.quantity and price is None:
            return _ZERO
        start = _ZERO
        if holding.open_quantity:
            if self._unmarked(holding.instrument_id) and price is not None:
                self._mark(holding.instrument_id, price)
            mark = self._marks.get(holding.instrument_id)
            if mark is None:
                return _ZERO
            start = (mark - holding.open_price) * holding.open_quantity
        return _unrealised(holding, price) - start

    def _price(self, instrument_id: InstrumentId) -> Decimal | None:
        """The latest price of today."""
        tick = self._market.latest(instrument_id)
        if tick is not None and self._today(tick.ts):
            return tick.price
        bars = self._market.bars(instrument_id, _MINUTE, 1)
        if bars and self._today(bars[-1].end_ts):
            return bars[-1].close
        return None

    def _today(self, ts: datetime) -> bool:
        return ts.astimezone(EXCHANGE_TZ).date() == self._day

    def _first_price(self, instrument_id: InstrumentId, price: Decimal, ts: datetime) -> None:
        self._roll()
        if self._today(ts) and self._unmarked(instrument_id):
            self._mark(instrument_id, price)

    def _unmarked(self, instrument_id: InstrumentId) -> bool:
        """Whether a carried position of it still waits for the day's first mark."""
        return instrument_id in self._waiting

    def _mark(self, instrument_id: InstrumentId, price: Decimal) -> None:
        self._marks[instrument_id] = price
        self._waiting.discard(instrument_id)
        if self._store is not None:
            assert self._day is not None
            self._store.add_mark(self._day, instrument_id, price)

    def _roll(self) -> None:
        today = self._clock.now().astimezone(EXCHANGE_TZ).date()
        if today == self._day:
            return
        self._day = today
        self._book.roll_to(today)
        self._marks = {} if self._store is None else dict(self._store.marks(today))
        carried = [h for h in self._book.holdings() if h.open_quantity]
        self._waiting = {h.instrument_id for h in carried} - self._marks.keys()
        left = len(carried)
        if left:
            _log.warning("%d position(s) left from an earlier day", left)
            if self._on_leftover is not None:
                self._on_leftover(left)


def _unrealised(holding: Holding, price: Decimal | None) -> Decimal:
    if price is None or not holding.quantity:
        return _ZERO
    return (price - holding.avg_price) * holding.quantity
