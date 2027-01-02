"""Stored or made-up market data as a feed, driving the simulated clock (spec 5.4, card P2-5).

Before an event is handed out, the timers due by its arrival run, in order, and the clock is moved
there. Recorded ticks arrive at their `recv_ts`, in the order they were stored, so that a late tick
is late again. Stored history has no arrival time: a bar arrives at its end, and bars of one instant
come by instrument id. The clock never goes backwards.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Iterator, Sequence
from collections.abc import Set as AbstractSet
from datetime import date, datetime, timedelta

from trading.core.clock import SimClock
from trading.core.errors import SafeMessageError
from trading.core.events import BarEvent, TickEvent
from trading.core.interfaces import FeedAdapter, MarketDataStore
from trading.core.models import FeedHealth
from trading.core.types import BarDataset, BrokerName, FeedState, InstrumentId, Timeframe

MAX_TIMERS_WITHOUT_PROGRESS = 1000  # a timer that keeps registering for "now" is a bug
_YIELD_EVERY = 1000  # events, so that the event loop can take a cancellation
_MINUTE_BARS = Timeframe("1m")

# The subscribed instruments give (arrival, event), in the order to hand them out.
Arrivals = Iterator[tuple[datetime, TickEvent | BarEvent]]
ReplaySource = Callable[[AbstractSet[InstrumentId]], Arrivals]


class ReplayError(SafeMessageError, RuntimeError):
    """The replay cannot go on."""


def tick_events(ticks: Sequence[TickEvent]) -> ReplaySource:
    """Ticks that are already in memory, in arrival order. None at all is not an error."""

    def read(wanted: AbstractSet[InstrumentId]) -> Arrivals:
        return ((t.recv_ts, t) for t in ticks if t.instrument_id in wanted)

    return read


def stored_ticks(store: MarketDataStore, days: Sequence[date]) -> ReplaySource:
    """Recorded days, each read as it is reached. A day with nothing to give is an error."""
    ordered = _days(days)

    def read(wanted: AbstractSet[InstrumentId]) -> Arrivals:
        for day in ordered:
            found = False
            for tick in store.read_ticks(day, wanted):
                found = True
                yield tick.recv_ts, tick
            if not found:
                raise _nothing("ticks", day)

    return read


def stored_bars(
    store: MarketDataStore, dataset: BarDataset, days: Sequence[date]
) -> ReplaySource:
    """The 1m bars of stored days. A day with nothing to give is an error."""
    ordered = _days(days)

    def read(wanted: AbstractSet[InstrumentId]) -> Arrivals:
        for day in ordered:
            found = False
            for stored in store.read_bars(dataset, day, wanted, _MINUTE_BARS):
                found = True
                yield stored.bar.end_ts, stored.bar
            if not found:
                raise _nothing("1m bars", day)

    return read


def _days(days: Sequence[date]) -> tuple[date, ...]:
    if not days:
        raise ReplayError("there are no days to replay")
    return tuple(sorted(set(days)))


def _nothing(what: str, day: date) -> ReplayError:
    return ReplayError(f"no stored {what} of the subscribed instruments on {day.isoformat()}")


class ReplayFeed(FeedAdapter):
    """The feed of a backtest. The composition root passes in the source and the clock.

    `dispatch` delivers what a timer published, and is called after every timer. `running` says
    whether to go on. `bar_delay` is how long after the last bar of the data the timers still run,
    so that the bars waiting for their boundary are closed.
    """

    name = BrokerName("replay")

    def __init__(
        self,
        source: ReplaySource,
        clock: SimClock,
        *,
        dispatch: Callable[[], None] = lambda: None,
        running: Callable[[], bool] = lambda: True,
        bar_delay: Callable[[], timedelta] = lambda: timedelta(0),
    ) -> None:
        self._source = source
        self._clock = clock
        self._dispatch = dispatch
        self._running = running
        self._bar_delay = bar_delay
        self._subscribed: set[InstrumentId] = set()
        self._connected = False
        self._last: datetime | None = None

    async def connect(self) -> None:
        self._connected = True

    async def subscribe(self, instruments: Sequence[InstrumentId]) -> None:
        """An instrument added while a day is being read is delivered from the next day."""
        self._subscribed.update(instruments)

    async def unsubscribe(self, instruments: Sequence[InstrumentId]) -> None:
        self._subscribed.difference_update(instruments)

    async def close(self) -> None:
        self._connected = False

    def health(self) -> FeedHealth:
        state = FeedState.CONNECTED if self._connected else FeedState.DISCONNECTED
        return FeedHealth(source=self.name, state=state, last_message_ts=self._last)

    async def events(self) -> AsyncGenerator[TickEvent | BarEvent, None]:
        if not self._connected:
            raise ReplayError("connect the feed before reading it")
        count = 0
        after_bar = False
        # The set itself, not a copy: a later day is read with what is subscribed then.
        for arrival, event in self._source(self._subscribed):
            if event.instrument_id not in self._subscribed:
                continue
            due = max(arrival, self._clock.now())
            if not self._run_timers_until(due):
                return
            self._clock.advance_to(due)
            self._last = self._clock.now()
            after_bar = isinstance(event, BarEvent)
            yield event
            count += 1
            if count % _YIELD_EVERY == 0:
                await asyncio.sleep(0)
        # Those registered for the last event's time, and those that close its bar.
        delay = self._bar_delay() if after_bar else timedelta(0)
        self._run_timers_until(self._clock.now() + delay)

    def _run_timers_until(self, limit: datetime) -> bool:
        """False once the engine has stopped."""
        reached = self._clock.now()
        fired_before = self._clock.timers_fired
        while self._running():
            due = self._clock.next_due()
            if due is None or due > limit:
                return True
            if due > reached:
                reached, fired_before = due, self._clock.timers_fired
            self._clock.advance_to(due)
            self._dispatch()
            if self._clock.timers_fired - fired_before > MAX_TIMERS_WITHOUT_PROGRESS:
                raise ReplayError(
                    f"more than {MAX_TIMERS_WITHOUT_PROGRESS} timers fired "
                    "without the time moving"
                )
        return False
