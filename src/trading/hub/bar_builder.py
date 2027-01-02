"""Ticks to 1-minute bars, 1-minute bars to higher timeframes (card P2-1).

A plain object: ticks or a timer go in, closed bars come out. It does not publish and has no clock,
so the same ticks give the same bars live and in replay.

A bar of length n starts a whole number of n after the open of its window and holds the ticks with
start <= ts < end. A session has one window, or two with a pause between them; each aligns to its
own open. The last bar of a window ends where the window does and may be short. A minute without a
tick has no bar. A closed bar is never changed: a tick for it is counted in `late_ticks` and left
out (decision 58). There is no grace here; whoever calls `close_due` waits first.

Open and close are the first and last tick to arrive, and volume is the sum of the ticks' volume
deltas. Open interest, bid and ask are the last seen.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal

from trading.core.events import BarEvent, TickEvent
from trading.core.models import TradingSession
from trading.core.types import BrokerName, InstrumentId, Timeframe

MINUTE_BARS = Timeframe("1m")
_MINUTE = timedelta(minutes=1)
_TIMEFRAME = re.compile(r"([1-9]\d*)([mh])")


def timeframe_length(timeframe: Timeframe) -> timedelta:
    """How long a bar of the timeframe is. ValueError if no such bar can be built."""
    match = _TIMEFRAME.fullmatch(timeframe)
    if match is None:
        raise ValueError("a timeframe is a number of minutes or hours, such as '5m' or '1h'")
    count = int(match[1])
    return timedelta(minutes=count) if match[2] == "m" else timedelta(hours=count)


def _window(
    ts: datetime, length: timedelta, session: TradingSession
) -> tuple[datetime, datetime]:
    """The bar that holds ts, which is within a window of the session."""
    window = session.window_at(ts)
    assert window is not None
    opens, closes = window
    start = opens + (ts - opens) // length * length
    return start, min(start + length, closes)


def bar_end(start: datetime, timeframe: Timeframe, session: TradingSession) -> datetime:
    """The end of the bar that starts at `start`. ValueError if no bar of the session does.

    A candle stamped with its start becomes an end-stamped BarEvent through this function.
    """
    length = timeframe_length(timeframe)
    if start.utcoffset() is None:
        raise ValueError("the timestamp has no timezone")
    if session.window_at(start) is not None:
        first, end = _window(start, length, session)
        if first == start:
            return end
    raise ValueError(f"not the start of a {timeframe} bar of the session")


@dataclass(frozen=True, slots=True)
class ClosedBar:
    bar: BarEvent
    sources: frozenset[BrokerName]  # every source of its ticks; bar.source is the last one's


@dataclass(slots=True)
class _Forming:
    """A bar still open. Never leaves this module."""

    start: datetime
    end: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    open_interest: int | None
    bid: Decimal | None
    ask: Decimal | None
    source: BrokerName | None
    sources: set[BrokerName] = field(default_factory=set)
    is_backfill: bool = False  # True if any part of it came from broker history

    def add(self, later: _Forming) -> None:
        self.high = max(self.high, later.high)
        self.low = min(self.low, later.low)
        self.close = later.close
        self.volume += later.volume
        if later.open_interest is not None:
            self.open_interest = later.open_interest
        if later.bid is not None:
            self.bid = later.bid
        if later.ask is not None:
            self.ask = later.ask
        self.source = later.source
        self.sources |= later.sources
        self.is_backfill = self.is_backfill or later.is_backfill

    def closed(self, instrument_id: InstrumentId, timeframe: Timeframe) -> ClosedBar:
        bar = BarEvent(
            ts=self.end,
            instrument_id=instrument_id,
            timeframe=timeframe,
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=self.volume,
            start_ts=self.start,
            end_ts=self.end,
            open_interest=self.open_interest,
            last_bid=self.bid,
            last_ask=self.ask,
            source=self.source,
            is_backfill=self.is_backfill,
        )
        return ClosedBar(bar, frozenset(self.sources))


class BarBuilder:
    """The bars of one session, for any number of instruments.

    Holds at most one open bar per instrument and timeframe.
    """

    def __init__(self, session: TradingSession, timeframes: Sequence[Timeframe] = ()) -> None:
        """1m bars are always built. `timeframes` are the higher ones."""
        self._session = session
        higher = {t: timeframe_length(t) for t in timeframes if t != MINUTE_BARS}
        self._higher = dict(sorted(higher.items(), key=lambda item: (item[1], item[0])))
        self._lengths = {MINUTE_BARS: _MINUTE, **self._higher}
        self._minutes: dict[InstrumentId, _Forming] = {}
        self._aggregates: dict[tuple[InstrumentId, Timeframe], _Forming] = {}
        self._closed_to: dict[InstrumentId, datetime] = {}  # the end of its last 1m bar
        self._timer_to = session.open  # the last whole minute the timer has passed
        self.late_ticks = 0
        self.out_of_session_ticks = 0
        self.bad_price_ticks = 0
        self.late_bars = 0

    @property
    def open_bars(self) -> int:
        return len(self._minutes) + len(self._aggregates)

    def on_tick(self, tick: TickEvent) -> tuple[ClosedBar, ...]:
        """The bars of this tick's instrument that it closes."""
        if not (tick.price.is_finite() and tick.price > 0):
            self.bad_price_ticks += 1
            return ()
        if self._session.window_at(tick.ts) is None:
            self.out_of_session_ticks += 1
            return ()
        instrument = tick.instrument_id
        forming = self._minutes.get(instrument)
        if forming is not None:
            oldest = forming.start
        else:
            oldest = self._closed_to.get(instrument, self._session.open)
        if tick.ts < max(oldest, self._timer_to):
            self.late_ticks += 1
            return ()
        closed = self._close(tick.ts, (instrument,))
        start, end = _window(tick.ts, _MINUTE, self._session)
        price = tick.price
        single = _Forming(
            start,
            end,
            price,
            price,
            price,
            price,
            tick.volume_delta,
            tick.open_interest,
            tick.bid,
            tick.ask,
            tick.source,
            {tick.source},
        )
        forming = self._minutes.get(instrument)
        if forming is None:
            self._minutes[instrument] = single
        else:
            forming.add(single)
        return closed

    def on_bar(self, bar: BarEvent) -> tuple[ClosedBar, ...]:
        """Take a finished 1m bar of the session. It is closed by close_due, like any other.

        Returns the bars of this instrument that it closes. A bar of a minute that is already
        held or closed is counted and dropped.
        """
        instrument = bar.instrument_id
        forming = self._minutes.get(instrument)
        if forming is not None:
            oldest = forming.end
        else:
            oldest = self._closed_to.get(instrument, self._session.open)
        if bar.start_ts < max(oldest, self._timer_to):
            self.late_bars += 1
            return ()
        closed = self._close(bar.start_ts, (instrument,))
        start, end = _window(bar.start_ts, _MINUTE, self._session)
        self._minutes[instrument] = _Forming(
            start,
            end,
            bar.open,
            bar.high,
            bar.low,
            bar.close,
            bar.volume,
            bar.open_interest,
            bar.last_bid,
            bar.last_ask,
            bar.source,
            set() if bar.source is None else {bar.source},
            bar.is_backfill,
        )
        return closed

    def close_due(self, through: datetime) -> tuple[ClosedBar, ...]:
        """Close every bar that ends at or before `through`, for all instruments."""
        if through.utcoffset() is None:
            raise ValueError("the timestamp has no timezone")
        if self._session.window_at(through) is not None:
            passed = _window(through, _MINUTE, self._session)[0]
        else:  # the end of the last window that is over: the close, or the start of the pause
            over = [closes for _, closes in self._session.windows if closes <= through]
            if not over:
                return ()
            passed = over[-1]
        self._timer_to = max(self._timer_to, passed)
        instruments = {*self._minutes, *(instrument for instrument, _ in self._aggregates)}
        return self._close(through, tuple(instruments))

    def _close(
        self, through: datetime, instruments: Sequence[InstrumentId]
    ) -> tuple[ClosedBar, ...]:
        closed: list[ClosedBar] = []
        for instrument in instruments:
            minute = self._minutes.get(instrument)
            if minute is not None and minute.end <= through:
                del self._minutes[instrument]
                self._closed_to[instrument] = minute.end
                closed.append(minute.closed(instrument, MINUTE_BARS))
                self._aggregate(instrument, minute)
            for timeframe in self._higher:
                aggregate = self._aggregates.get((instrument, timeframe))
                if aggregate is not None and aggregate.end <= through:
                    del self._aggregates[instrument, timeframe]
                    closed.append(aggregate.closed(instrument, timeframe))
        closed.sort(
            key=lambda c: (c.bar.end_ts, self._lengths[c.bar.timeframe], c.bar.instrument_id)
        )
        return tuple(closed)

    def _aggregate(self, instrument: InstrumentId, minute: _Forming) -> None:
        for timeframe, length in self._higher.items():
            aggregate = self._aggregates.get((instrument, timeframe))
            if aggregate is None:
                start, end = _window(minute.start, length, self._session)
                self._aggregates[instrument, timeframe] = replace(
                    minute, start=start, end=end, sources=set(minute.sources)
                )
            else:
                aggregate.add(minute)
