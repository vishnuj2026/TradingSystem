"""The single source of market data during a session (spec section 5.5, card P2-2).

Ticks arrive from the bus. The hub keeps the latest tick, the recent ticks and the closed bars of
each instrument, builds the bars and publishes them. It is the read-only MarketDataView of the
resolver, risk, portfolio and strategies, and a critical subscriber (decision 59).

A bar closes on the first tick of its instrument at or after its end, or on a timer that waits
`bar_grace_ms` after the end. Bars that close together are published lower timeframe first, then
by instrument id, so that runs repeat exactly. Every registered timeframe is built for every
instrument that ticks.

Only ticks of the clock's day and inside their exchange's session are served. The others are
counted and dropped; the journal has them. Every structure is bounded by the number of
instruments and the configured sizes.

Before anything else, `load_history` can take the 1m bars of earlier days, for warm-up (card
P3-4). They are kept like any closed bar, and nothing is published.

After a restart, `restore` runs the journaled ticks through the same code before anything else
happens. It publishes nothing, since those bars are history and no one may trade on them again.
Each tick first closes the bars a timer would have closed by the time it arrived. A bar that
overlaps a time the process was down is dropped (decision 60). That time starts before the last
journaled tick arrived, by the journal's batch wait and the bar grace: a tick may have been lost
unwritten, and could have belonged to a bar that ended just before (decision 71).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import islice
from typing import TypeVar

from trading.core.clock import EXCHANGE_TZ
from trading.core.config import HubConfig
from trading.core.events import BarEvent, TickEvent
from trading.core.interfaces import Clock, EventBus, FeedAdapter, MarketDataView, TimerHandle
from trading.core.models import TradingSession
from trading.core.types import InstrumentId, Timeframe
from trading.hub.bar_builder import (
    MINUTE_BARS,
    BarBuilder,
    ClosedBar,
    bar_end,
    timeframe_length,
)
from trading.hub.journal import BATCH_WAIT

_MINUTE = timedelta(minutes=1)
_SHORTEST_DELAY = timedelta(microseconds=1)
T = TypeVar("T")

# The hours an instrument keeps on a day, or None if its exchange is closed. It raises rather
# than guess.
SessionFor = Callable[[InstrumentId, date], TradingSession | None]


class MarketDataHub(MarketDataView):
    def __init__(
        self,
        clock: Clock,
        bus: EventBus,
        settings: HubConfig,
        session_for: SessionFor,
        *,
        on_closed: Callable[[ClosedBar], None] | None = None,
    ) -> None:
        """`on_closed` is given every closed bar the hub keeps, with its sources, in publish
        order. Also while restoring, when nothing is published.
        """
        self._on_closed = on_closed
        self._clock = clock
        self._bus = bus
        self._session_for = session_for
        self._grace = timedelta(milliseconds=settings.bar_grace_ms)  # the ticks'; never changes
        self._wait = self._grace  # of the boundary timer: the bar delay once bars are fed
        self._quote_max_age = timedelta(milliseconds=settings.quote_max_age_ms)
        self._recent_size = settings.recent_ticks
        self._bars_size = settings.closed_bars

        self._needed: set[InstrumentId] = set()
        self._subscribed: set[InstrumentId] = set()
        self._timeframes: set[Timeframe] = set()

        self._latest: dict[InstrumentId, TickEvent] = {}
        self._recent: dict[InstrumentId, deque[TickEvent]] = {}
        self._bars: dict[tuple[InstrumentId, Timeframe], deque[BarEvent]] = {}

        self._day: date | None = None  # of the builders below
        self._builders: dict[TradingSession, BarBuilder] = {}
        self._timer: TimerHandle | None = None
        self._boundary: datetime | None = None  # the one the timer is for
        self._timed_to: datetime | None = None  # the last one a timer has closed
        self._gaps: list[tuple[datetime, datetime]] = []  # when the process was down, one a restart
        self._restoring = False
        self._live = False  # a tick, a bar or a restore has arrived
        self._history = False  # load_history has run

        self.out_of_session_ticks = 0
        self.bad_price_ticks = 0
        self.out_of_session_bars = 0
        self.bad_price_bars = 0
        self._late_before_today = 0
        self._late_bars_before_today = 0

    @property
    def late_ticks(self) -> int:
        """Ticks left out of bars because their bar had closed (decision 58)."""
        return self._late_before_today + sum(b.late_ticks for b in self._builders.values())

    @property
    def late_bars(self) -> int:
        """Bars given to on_bar for a minute that was already held or closed."""
        return self._late_bars_before_today + sum(b.late_bars for b in self._builders.values())

    # --- Needs ------------------------------------------------------------------------------

    def register_need(self, instrument_id: InstrumentId, timeframe: Timeframe) -> None:
        """Instruments may be added at any time, timeframes only before the first tick."""
        timeframe_length(timeframe)
        if timeframe != MINUTE_BARS and timeframe not in self._timeframes:
            if self._day is not None or self._history:
                raise ValueError(
                    "register every higher timeframe before the first tick or bar of history"
                )
            self._timeframes.add(timeframe)
        self._needed.add(instrument_id)

    async def subscribe(self, feed: FeedAdapter) -> None:
        """Hand the feed the needed instruments it does not have yet, each once."""
        new = sorted(self._needed - self._subscribed)
        if new:
            await feed.subscribe(new)
            self._subscribed.update(new)

    # --- Stored history ---------------------------------------------------------------------

    def load_history(self, bars: Iterable[BarEvent]) -> None:
        """Take the 1m bars of days before the clock's day, oldest day first, and build the
        higher timeframes from them. They are held like any closed bar; nothing is published and
        `on_closed` is not called. Once, before the first tick, bar or `restore`.
        """
        if self._live or self._history:
            raise RuntimeError("history is loaded once, before anything live or restored")
        self._history = True
        today = self._clock.now().astimezone(EXCHANGE_TZ).date()
        day: date | None = None
        builders: dict[TradingSession, BarBuilder] = {}
        closed: list[ClosedBar] = []

        def finish() -> None:
            for session, builder in builders.items():
                closed.extend(builder.close_due(session.close))
                self._late_bars_before_today += builder.late_bars
            for item in _in_order(closed):
                self._keep(item.bar)
            builders.clear()
            closed.clear()

        for bar in bars:
            if bar.timeframe != MINUTE_BARS:
                raise ValueError("the hub takes 1m bars only")
            if not _priced(bar):
                self.bad_price_bars += 1
                continue
            its_day = bar.start_ts.astimezone(EXCHANGE_TZ).date()
            if its_day >= today or (day is not None and its_day < day):
                raise ValueError("history is of earlier days, oldest day first")
            if its_day != day:
                finish()
                day = its_day
            session = self._session_for(bar.instrument_id, its_day)
            if session is None or not _is_minute_of(session, bar):
                self.out_of_session_bars += 1
                continue
            builder = builders.get(session)
            if builder is None:
                builder = builders[session] = BarBuilder(session, tuple(self._timeframes))
            closed.extend(builder.on_bar(bar))
        finish()

    # --- Restart ----------------------------------------------------------------------------

    def restore(
        self,
        ticks: Iterable[TickEvent],
        gaps: Iterable[tuple[datetime, datetime]],
        resume: datetime,
    ) -> tuple[datetime, datetime] | None:
        """Rebuild today's state from the journal. Call before the first tick.

        `gaps` are the earlier times the process was down, `resume` is when it came back. What the
        process saw is known up to a little before the last tick arrived, or not at all today.
        Returns the time from then to `resume`, for the journal to keep.
        """
        if self._day is not None:
            raise RuntimeError("the hub can only be restored before its first tick")
        self._live = True
        self._gaps = list(gaps)
        heard: datetime | None = None
        self._restoring = True
        try:
            for tick in ticks:
                self._fire_due(tick.recv_ts)
                self.on_tick(tick)
                heard = tick.recv_ts if heard is None else max(heard, tick.recv_ts)
            if heard is None:
                midnight = resume.astimezone(EXCHANGE_TZ)
                down = midnight.replace(hour=0, minute=0, second=0, microsecond=0)
            else:
                down = heard - BATCH_WAIT - self._grace
            gap = (down, resume) if down < resume else None
            if gap is not None:
                self._gaps.append(gap)
                self._drop_broken_bars()  # some were closed while replaying, before this
            self._fire_due(resume)
        finally:
            self._restoring = False
        if self._boundary is not None:
            self._arm(self._boundary)
        return gap

    def _fire_due(self, now: datetime) -> None:
        """While restoring: do what the boundary timer would have done by `now`."""
        while self._boundary is not None and self._boundary + self._grace <= now:
            self._on_timer()

    # --- Ticks ------------------------------------------------------------------------------

    def on_tick(self, tick: TickEvent) -> None:
        self._live = True
        if not (tick.price.is_finite() and tick.price > 0):
            self.bad_price_ticks += 1
            return
        instrument = tick.instrument_id
        day = tick.ts.astimezone(EXCHANGE_TZ).date()
        session = None
        if day == self._clock.now().astimezone(EXCHANGE_TZ).date():
            session = self._session_for(instrument, day)
        if session is None or session.window_at(tick.ts) is None:
            self.out_of_session_ticks += 1
            return

        latest = self._latest.get(instrument)
        if latest is None or tick.ts >= latest.ts:
            self._latest[instrument] = tick
        recent = self._recent.get(instrument)
        if recent is None:
            recent = self._recent[instrument] = deque(maxlen=self._recent_size)
        recent.append(tick)

        builder = self._builder(session)
        self._publish(builder.on_tick(tick))
        self._close_at(_boundary_after(session, tick.ts))

    def _builder(self, session: TradingSession) -> BarBuilder:
        if session.day != self._day:
            self._end_day()
            self._day = session.day
        builder = self._builders.get(session)
        if builder is None:
            builder = BarBuilder(session, tuple(self._timeframes))
            self._builders[session] = builder
        return builder

    def _end_day(self) -> None:
        """Close what the last day left open, and let its builders go."""
        self._publish(
            closed for s, b in self._builders.items() for closed in b.close_due(s.close)
        )
        self._late_before_today = self.late_ticks
        self._late_bars_before_today = self.late_bars
        self._builders.clear()

    # --- Bars as input ----------------------------------------------------------------------

    @property
    def tick_grace(self) -> timedelta:
        """How long after a boundary a tick for the bar before it may still arrive."""
        return self._grace

    @property
    def bar_delay(self) -> timedelta:
        """How long after its end a bar given to on_bar is published."""
        return max(self._grace, _SHORTEST_DELAY)

    def on_bar(self, bar: BarEvent) -> None:
        """A finished 1m bar from a feed that has no ticks (stored history).

        It is published like a bar built from ticks, after the boundary timer, and the higher
        timeframes are built from it. It gives no latest tick, so no price for `latest` or `mid`.
        """
        if bar.timeframe != MINUTE_BARS:
            raise ValueError("the hub takes 1m bars only")
        self._live = True
        if not _priced(bar):
            self.bad_price_bars += 1
            return
        day = bar.start_ts.astimezone(EXCHANGE_TZ).date()
        session = None
        if day == self._clock.now().astimezone(EXCHANGE_TZ).date():
            session = self._session_for(bar.instrument_id, day)
        if session is None or not _is_minute_of(session, bar):
            self.out_of_session_bars += 1
            return
        # The other bars of this minute must arrive before it is closed, even with no grace.
        self._wait = self.bar_delay
        builder = self._builder(session)
        self._publish(builder.on_bar(bar))
        self._close_at(bar.end_ts)

    # --- The boundary timer -----------------------------------------------------------------

    def _close_at(self, boundary: datetime) -> None:
        """Have a timer for `boundary`, or for an earlier one that is already waiting."""
        if self._timed_to is not None and boundary <= self._timed_to:
            return
        if self._boundary is not None and self._boundary <= boundary:
            return
        if self._timer is not None:
            self._timer.cancel()
        self._boundary = boundary
        if not self._restoring:
            self._arm(boundary)

    def _arm(self, boundary: datetime) -> None:
        self._timer = self._clock.call_at(boundary + self._wait, self._on_timer, critical=True)

    def _on_timer(self) -> None:
        boundary = self._boundary
        assert boundary is not None
        self._boundary = self._timer = None
        self._timed_to = boundary
        self._publish(c for b in self._builders.values() for c in b.close_due(boundary))
        waiting = [s for s, b in self._builders.items() if b.open_bars]
        if waiting:
            self._close_at(min(_boundary_after(s, boundary) for s in waiting))

    def _publish(self, closed: Iterable[ClosedBar]) -> None:
        for item in _in_order(closed):
            bar = item.bar
            if self._broken(bar):
                continue
            self._keep(bar)
            if self._on_closed is not None:
                self._on_closed(item)
            if not self._restoring:
                self._bus.publish(bar)

    def _keep(self, bar: BarEvent) -> None:
        kept = self._bars.get((bar.instrument_id, bar.timeframe))
        if kept is None:
            kept = deque(maxlen=self._bars_size)
            self._bars[bar.instrument_id, bar.timeframe] = kept
        kept.append(bar)

    def _broken(self, bar: BarEvent) -> bool:
        """Whether the process was down for part of the bar's time."""
        return any(bar.start_ts < back and bar.end_ts > down for down, back in self._gaps)

    def _drop_broken_bars(self) -> None:
        for key, kept in self._bars.items():
            self._bars[key] = deque((b for b in kept if not self._broken(b)), maxlen=kept.maxlen)

    # --- MarketDataView ---------------------------------------------------------------------

    def latest(self, instrument_id: InstrumentId) -> TickEvent | None:
        return self._latest.get(instrument_id)

    def recent(self, instrument_id: InstrumentId, n: int) -> Sequence[TickEvent]:
        """The last n ticks, in the order they arrived."""
        return _last(self._recent.get(instrument_id), n)

    def bars(
        self, instrument_id: InstrumentId, timeframe: Timeframe, n: int
    ) -> Sequence[BarEvent]:
        return _last(self._bars.get((instrument_id, timeframe)), n)

    def mid(self, instrument_id: InstrumentId) -> Decimal | None:
        """The middle of the latest tick's quote, if that tick is fresh and has a usable one."""
        tick = self._latest.get(instrument_id)
        if tick is None or self._clock.now() - tick.ts > self._quote_max_age:
            return None
        bid, ask = tick.bid, tick.ask
        if bid is None or ask is None or not (bid.is_finite() and ask.is_finite()):
            return None
        if not 0 < bid <= ask:
            return None
        return (bid + ask) / 2


def _in_order(closed: Iterable[ClosedBar]) -> list[ClosedBar]:
    """Publish order: by end, then the shorter timeframe, then the instrument."""
    return sorted(
        closed,
        key=lambda c: (c.bar.end_ts, timeframe_length(c.bar.timeframe), c.bar.instrument_id),
    )


def _priced(bar: BarEvent) -> bool:
    return all(p.is_finite() and p > 0 for p in (bar.open, bar.high, bar.low, bar.close))


def _is_minute_of(session: TradingSession, bar: BarEvent) -> bool:
    try:
        return bar.end_ts == bar_end(bar.start_ts, MINUTE_BARS, session)
    except ValueError:
        return False


def _boundary_after(session: TradingSession, ts: datetime) -> datetime:
    """The first minute boundary after `ts` in its window of the session, or that window's end."""
    opens, closes = session.window_at(ts) or (session.open, session.close)
    return min(opens + ((ts - opens) // _MINUTE + 1) * _MINUTE, closes)


def _last(kept: deque[T] | None, n: int) -> Sequence[T]:
    if kept is None or n <= 0:
        return ()
    return tuple(reversed(tuple(islice(reversed(kept), n))))
