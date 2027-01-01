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
from trading.hub.bar_builder import MINUTE_BARS, BarBuilder, ClosedBar, timeframe_length

_MINUTE = timedelta(minutes=1)
T = TypeVar("T")

# The hours an instrument keeps on a day, or None if its exchange is closed. It raises rather
# than guess.
SessionFor = Callable[[InstrumentId, date], TradingSession | None]


class MarketDataHub(MarketDataView):
    def __init__(
        self, clock: Clock, bus: EventBus, settings: HubConfig, session_for: SessionFor
    ) -> None:
        self._clock = clock
        self._bus = bus
        self._session_for = session_for
        self._grace = timedelta(milliseconds=settings.bar_grace_ms)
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

        self.out_of_session_ticks = 0
        self.bad_price_ticks = 0
        self._late_before_today = 0

    @property
    def late_ticks(self) -> int:
        """Ticks left out of bars because their bar had closed (decision 58)."""
        return self._late_before_today + sum(b.late_ticks for b in self._builders.values())

    # --- Needs ------------------------------------------------------------------------------

    def register_need(self, instrument_id: InstrumentId, timeframe: Timeframe) -> None:
        """Instruments may be added at any time, timeframes only before the first tick."""
        timeframe_length(timeframe)
        if timeframe != MINUTE_BARS and timeframe not in self._timeframes:
            if self._day is not None:
                raise ValueError("register every higher timeframe before the first tick")
            self._timeframes.add(timeframe)
        self._needed.add(instrument_id)

    async def subscribe(self, feed: FeedAdapter) -> None:
        """Hand the feed the needed instruments it does not have yet, each once."""
        new = sorted(self._needed - self._subscribed)
        if new:
            await feed.subscribe(new)
            self._subscribed.update(new)

    # --- Ticks ------------------------------------------------------------------------------

    def on_tick(self, tick: TickEvent) -> None:
        if not (tick.price.is_finite() and tick.price > 0):
            self.bad_price_ticks += 1
            return
        instrument = tick.instrument_id
        day = tick.ts.astimezone(EXCHANGE_TZ).date()
        session = None
        if day == self._clock.now().astimezone(EXCHANGE_TZ).date():
            session = self._session_for(instrument, day)
        if session is None or not session.open <= tick.ts < session.close:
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
        self._builders.clear()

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
        self._timer = self._clock.call_at(boundary + self._grace, self._on_timer, critical=True)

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
        bars = sorted(
            (c.bar for c in closed),
            key=lambda b: (b.end_ts, timeframe_length(b.timeframe), b.instrument_id),
        )
        for bar in bars:
            kept = self._bars.get((bar.instrument_id, bar.timeframe))
            if kept is None:
                kept = deque(maxlen=self._bars_size)
                self._bars[bar.instrument_id, bar.timeframe] = kept
            kept.append(bar)
            self._bus.publish(bar)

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


def _boundary_after(session: TradingSession, ts: datetime) -> datetime:
    """The first minute boundary of the session after `ts`, or its close."""
    return min(session.open + ((ts - session.open) // _MINUTE + 1) * _MINUTE, session.close)


def _last(kept: deque[T] | None, n: int) -> Sequence[T]:
    if kept is None or n <= 0:
        return ()
    return tuple(reversed(tuple(islice(reversed(kept), n))))
