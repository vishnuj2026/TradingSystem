"""Market data hub tests (task card P2-2). All instruments, prices and hours are made up."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from trading.core.bus import InProcessEventBus
from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.config import HubConfig
from trading.core.events import BarEvent, TickEvent
from trading.core.interfaces import FeedAdapter, MarketDataView
from trading.core.models import FeedHealth, TradingSession
from trading.core.types import BrokerName, InstrumentId, SessionKind, Timeframe
from trading.hub.bar_builder import ClosedBar
from trading.hub.hub import MarketDataHub, SessionFor

DAY = date(2027, 1, 4)
A = InstrumentId("NSE:AAA")
B = InstrumentId("NSE:BBB")
C = InstrumentId("NSE:CCC")
LATE_HOURS = InstrumentId("FAKE:LATE")  # its exchange opens at 10:00
M1 = Timeframe("1m")
M5 = Timeframe("5m")
MS = timedelta(milliseconds=1)


def at(hour: int, minute: int, second: float = 0, day: date = DAY) -> datetime:
    start = datetime(day.year, day.month, day.day, hour, minute, tzinfo=EXCHANGE_TZ)
    return start + timedelta(seconds=second)


def session_for(instrument: InstrumentId, day: date) -> TradingSession | None:
    if day.weekday() >= 5:
        return None
    if instrument == LATE_HOURS:
        return TradingSession("FAKE", day, at(10, 0, day=day), at(11, 0, day=day))
    return TradingSession("NSE", day, at(9, 15, day=day), at(15, 30, day=day))


def tick(
    ts: datetime,
    instrument: InstrumentId = A,
    price: str = "100",
    *,
    bid: str | None = None,
    ask: str | None = None,
    volume: int = 1,
    source: str = "fake",
) -> TickEvent:
    return TickEvent(
        ts=ts,
        instrument_id=instrument,
        price=Decimal(price),
        volume_delta=volume,
        bid=None if bid is None else Decimal(bid),
        ask=None if ask is None else Decimal(ask),
        recv_ts=ts,
        source=BrokerName(source),
    )


class Rig:
    """A hub on a simulated clock and a real bus, driven like the replay driver does."""

    def __init__(
        self, start: datetime | None = None, hours: SessionFor = session_for, **settings: int
    ) -> None:
        self.bus = InProcessEventBus(lambda fault: None)
        self.clock = SimClock(
            start or at(9, 0),
            self.bus.report_critical_failure,
            lambda: self.bus.faulted,
            lambda: None,
        )
        self.hub = MarketDataHub(self.clock, self.bus, HubConfig(**settings), hours)
        self.published: list[BarEvent] = []
        self.bus.subscribe(TickEvent, self.hub.on_tick, critical=True)
        self.bus.subscribe(BarEvent, self.published.append, critical=True)

    def run_to(self, ts: datetime) -> None:
        while (due := self.clock.next_due()) is not None and due <= ts:
            self.clock.advance_to(due)
            self.bus.dispatch_pending()
        self.clock.advance_to(ts)

    def send(self, *ticks: TickEvent) -> None:
        for one in ticks:
            self.run_to(max(one.ts, self.clock.now()))
            self.bus.publish(one)
            self.bus.dispatch_pending()

    def names(self) -> list[tuple[str, str, datetime]]:
        return [(b.instrument_id, b.timeframe, b.end_ts) for b in self.published]


class FakeFeed(FeedAdapter):
    name = BrokerName("fake")

    def __init__(self) -> None:
        self.calls: list[list[InstrumentId]] = []

    async def connect(self) -> None: ...

    async def subscribe(self, instruments: Sequence[InstrumentId]) -> None:
        self.calls.append(list(instruments))

    async def unsubscribe(self, instruments: Sequence[InstrumentId]) -> None: ...

    def health(self) -> FeedHealth:
        raise NotImplementedError

    def events(self) -> AsyncIterator[TickEvent | BarEvent]:
        raise NotImplementedError

    async def close(self) -> None: ...


def test_the_hub_is_a_market_data_view() -> None:
    assert isinstance(Rig().hub, MarketDataView)


def test_latest_recent_and_bars_give_the_values_and_stay_bounded() -> None:
    rig = Rig(recent_ticks=3, closed_bars=2)
    ticks = [tick(at(9, 15 + n, 1), price=str(100 + n)) for n in range(5)]
    rig.send(*ticks)
    assert rig.hub.latest(A) == ticks[-1]
    assert list(rig.hub.recent(A, 2)) == ticks[-2:]
    assert list(rig.hub.recent(A, 100)) == ticks[-3:]  # the buffer holds 3
    assert [bar.close for bar in rig.hub.bars(A, M1, 100)] == [Decimal(102), Decimal(103)]
    assert [bar.close for bar in rig.hub.bars(A, M1, 1)] == [Decimal(103)]
    assert len(rig.published) == 4  # every bar is published, kept or not


def test_bars_returns_closed_bars_only_oldest_first() -> None:
    rig = Rig()
    rig.send(tick(at(9, 15, 1)))
    assert list(rig.hub.bars(A, M1, 10)) == []
    rig.send(tick(at(9, 16, 1)), tick(at(9, 17, 1)))
    assert [bar.end_ts for bar in rig.hub.bars(A, M1, 10)] == [at(9, 16), at(9, 17)]


@pytest.mark.parametrize("n", [0, -1])
def test_asking_for_nothing_gives_nothing(n: int) -> None:
    rig = Rig()
    rig.send(tick(at(9, 15, 1)), tick(at(9, 16, 1)))
    assert list(rig.hub.recent(A, n)) == []
    assert list(rig.hub.bars(A, M1, n)) == []


def test_an_unknown_instrument_has_no_data() -> None:
    hub = Rig().hub
    assert (hub.latest(A), hub.mid(A)) == (None, None)
    assert list(hub.recent(A, 5)) == []
    assert list(hub.bars(A, M1, 5)) == []


def test_an_older_tick_does_not_replace_the_latest() -> None:
    rig = Rig()
    newer, older = tick(at(9, 15, 5)), tick(at(9, 15, 2), price="99")
    rig.send(newer, older)
    assert rig.hub.latest(A) == newer
    assert list(rig.hub.recent(A, 5)) == [newer, older]  # as received


def test_mid_is_the_middle_of_a_fresh_quote() -> None:
    rig = Rig(quote_max_age_ms=5000)
    rig.send(tick(at(9, 15, 1), price="500", bid="100.05", ask="100.15"))
    assert rig.hub.mid(A) == Decimal("100.10")
    rig.run_to(at(9, 15, 6))
    assert rig.hub.mid(A) == Decimal("100.10")  # exactly the age limit
    rig.run_to(at(9, 15, 6) + MS)
    assert rig.hub.mid(A) is None


@pytest.mark.parametrize(
    ("bid", "ask"),
    [(None, None), ("100", None), (None, "100"), ("101", "100"), ("0", "100"), ("100", "0")],
)
def test_mid_is_none_without_a_usable_quote(bid: str | None, ask: str | None) -> None:
    rig = Rig()
    rig.send(tick(at(9, 15, 1), bid="99", ask="101"), tick(at(9, 15, 2), bid=bid, ask=ask))
    assert rig.hub.mid(A) is None  # never the last traded price, nor an older quote


@pytest.mark.parametrize(
    "ts",
    [at(9, 14, 59), at(15, 30), at(10, 0, day=date(2027, 1, 1))],
    ids=["pre-open", "at the close", "another day"],
)
def test_ticks_outside_todays_session_are_counted_and_not_served(ts: datetime) -> None:
    rig = Rig()
    rig.bus.publish(tick(ts))
    rig.bus.dispatch_pending()
    assert rig.hub.latest(A) is None
    assert list(rig.hub.recent(A, 5)) == []
    assert rig.hub.out_of_session_ticks == 1
    assert rig.clock.next_due() is None


def test_a_day_without_a_session_takes_no_ticks() -> None:
    saturday = date(2027, 1, 9)
    rig = Rig(at(9, 0, day=saturday))
    rig.send(tick(at(10, 0, day=saturday)))
    assert (rig.hub.latest(A), rig.hub.out_of_session_ticks) == (None, 1)


@pytest.mark.parametrize("price", ["0", "-1", "NaN", "Infinity"])
def test_a_tick_without_a_usable_price_is_counted_and_not_served(price: str) -> None:
    rig = Rig()
    rig.send(tick(at(9, 15, 1), price=price))
    assert (rig.hub.latest(A), rig.hub.bad_price_ticks) == (None, 1)


def test_needs_from_two_callers_subscribe_each_instrument_once() -> None:
    rig, feed = Rig(), FakeFeed()
    for instrument, timeframe in [(B, M1), (A, M5), (B, M5), (A, M5)]:
        rig.hub.register_need(instrument, timeframe)
    asyncio.run(rig.hub.subscribe(feed))
    assert feed.calls == [[A, B]]
    rig.hub.register_need(A, M1)
    rig.hub.register_need(C, M1)
    asyncio.run(rig.hub.subscribe(feed))
    asyncio.run(rig.hub.subscribe(feed))
    assert feed.calls == [[A, B], [C]]


def test_a_failed_subscribe_is_tried_again() -> None:
    class Broken(FakeFeed):
        async def subscribe(self, instruments: Sequence[InstrumentId]) -> None:
            raise ConnectionError

    rig, feed = Rig(), FakeFeed()
    rig.hub.register_need(A, M1)
    with pytest.raises(ConnectionError):
        asyncio.run(rig.hub.subscribe(Broken()))
    asyncio.run(rig.hub.subscribe(feed))
    assert feed.calls == [[A]]


@pytest.mark.parametrize("timeframe", ["1d", "0m", "five"])
def test_a_timeframe_the_bar_builder_cannot_build_is_refused(timeframe: str) -> None:
    with pytest.raises(ValueError, match="timeframe"):
        Rig().hub.register_need(A, Timeframe(timeframe))


def test_higher_timeframes_are_registered_before_the_first_tick() -> None:
    rig = Rig()
    rig.hub.register_need(A, M5)
    rig.send(tick(at(9, 15, 1)))
    rig.hub.register_need(B, M1)  # a new instrument is fine
    rig.hub.register_need(B, M5)  # so is a timeframe already built
    with pytest.raises(ValueError, match="before the first tick"):
        rig.hub.register_need(A, Timeframe("15m"))


def test_a_bar_closes_by_timer_when_no_further_tick_arrives() -> None:
    rig = Rig(bar_grace_ms=800)
    rig.send(tick(at(9, 15, 1)))
    rig.run_to(at(9, 16) + 799 * MS)
    assert rig.published == []
    rig.run_to(at(9, 16) + 800 * MS)
    assert rig.names() == [(A, M1, at(9, 16))]
    assert rig.clock.next_due() is None  # nothing is open, so no timer is left


def test_a_higher_bar_closes_by_timer_after_minutes_without_ticks() -> None:
    rig = Rig()
    rig.hub.register_need(A, M5)
    rig.send(tick(at(9, 16, 1)))
    rig.run_to(at(9, 25))
    assert rig.names() == [(A, M1, at(9, 17)), (A, M5, at(9, 20))]
    assert rig.clock.next_due() is None


def test_the_last_bar_of_the_session_closes_at_the_close() -> None:
    rig = Rig()
    rig.hub.register_need(A, Timeframe("1h"))
    rig.send(tick(at(15, 29, 59)))
    rig.run_to(at(15, 31))
    assert rig.names() == [(A, M1, at(15, 30)), (A, Timeframe("1h"), at(15, 30))]


def test_a_tick_within_the_grace_joins_the_bar_and_a_later_one_is_counted() -> None:
    rig = Rig(bar_grace_ms=2000)
    rig.send(tick(at(9, 15, 1), price="100"), tick(at(9, 15, 30), B))
    rig.run_to(at(9, 16, 1))
    rig.bus.publish(tick(at(9, 15, 59), price="105"))  # arrives a second after the boundary
    rig.bus.dispatch_pending()
    rig.run_to(at(9, 16, 2))
    first = rig.published[0]
    assert (first.instrument_id, first.high) == (A, Decimal(105))
    rig.bus.publish(tick(at(9, 15, 59), price="200"))
    rig.bus.dispatch_pending()
    rig.run_to(at(9, 20))
    assert rig.hub.late_ticks == 1
    assert list(rig.hub.bars(A, M1, 10)) == [first]
    assert len(rig.published) == 2  # never changed or published again


def test_a_lagging_instrument_is_still_closed_at_its_own_boundary() -> None:
    rig = Rig()
    rig.send(tick(at(9, 19, 30)))
    rig.bus.publish(tick(at(9, 17, 30), B))  # far behind the first
    rig.bus.dispatch_pending()
    rig.run_to(at(9, 19, 32))
    assert rig.names() == [(B, M1, at(9, 18))]
    rig.run_to(at(9, 21))
    assert rig.names() == [(B, M1, at(9, 18)), (A, M1, at(9, 20))]


def _several_at_once() -> Rig:
    rig = Rig()
    for instrument in (C, A, B):
        rig.hub.register_need(instrument, M5)
    rig.send(tick(at(9, 19, 1), C), tick(at(9, 19, 2), A), tick(at(9, 19, 3), B))
    rig.run_to(at(9, 25))
    return rig


def test_bars_closing_at_one_instant_come_lower_timeframe_first_then_by_instrument() -> None:
    first = _several_at_once()
    assert [(i, t) for i, t, _ in first.names()] == [
        (A, M1),
        (B, M1),
        (C, M1),
        (A, M5),
        (B, M5),
        (C, M5),
    ]
    assert first.published == _several_at_once().published


def test_the_order_holds_across_exchanges_with_different_hours() -> None:
    rig = Rig()
    rig.hub.register_need(A, M5)
    rig.send(tick(at(10, 4, 1)), tick(at(10, 4, 2), LATE_HOURS))
    rig.run_to(at(10, 10))
    assert [(i, t) for i, t, _ in rig.names()] == [
        (LATE_HOURS, M1),
        (A, M1),
        (LATE_HOURS, M5),
        (A, M5),
    ]


def test_bars_close_while_the_bus_is_faulted() -> None:
    rig = Rig()
    rig.send(tick(at(9, 15, 1)))
    rig.bus.report_critical_failure("test", RuntimeError(), at(9, 15, 1))
    rig.run_to(at(9, 17))
    assert rig.names() == [(A, M1, at(9, 16))]


def test_every_published_bar_has_a_source() -> None:
    rig = Rig()
    rig.send(tick(at(9, 15, 1), source="one"), tick(at(9, 15, 2), source="two"))
    rig.run_to(at(9, 17))
    assert [bar.source for bar in rig.published] == [BrokerName("two")]


def test_the_next_day_starts_new_bars() -> None:
    rig = Rig()
    next_day = date(2027, 1, 5)
    rig.send(tick(at(9, 15, 1)))
    rig.run_to(at(9, 17))
    rig.send(tick(at(9, 15, 1, day=next_day)))
    rig.run_to(at(9, 17, day=next_day))
    assert [bar.end_ts for bar in rig.hub.bars(A, M1, 10)] == [
        at(9, 16),
        at(9, 16, day=next_day),
    ]


def test_late_ticks_stay_counted_after_the_day_changes() -> None:
    rig = Rig()
    next_day = date(2027, 1, 5)
    rig.send(tick(at(9, 15, 1)))
    rig.run_to(at(9, 17))
    rig.bus.publish(tick(at(9, 15, 2)))
    rig.bus.dispatch_pending()
    rig.send(tick(at(9, 15, 1, day=next_day)))
    assert rig.hub.late_ticks == 1


# --- The closed-bar callback --------------------------------------------------------------


def test_a_callback_gets_every_closed_bar_with_its_sources_in_publish_order() -> None:
    rig = Rig()
    closed: list[ClosedBar] = []
    bus = InProcessEventBus(lambda _fault: None)
    rig.hub = MarketDataHub(rig.clock, bus, HubConfig(), session_for, on_closed=closed.append)
    published: list[BarEvent] = []
    bus.subscribe(BarEvent, published.append, critical=True)

    for one in (tick(at(9, 15, 1), B), tick(at(9, 15, 2), A, source="other")):
        rig.clock.advance_to(one.recv_ts)
        rig.hub.on_tick(one)
    rig.clock.advance_to(at(9, 17))
    bus.dispatch_pending()

    assert [item.bar for item in closed] == published
    assert [(item.bar.instrument_id, sorted(item.sources)) for item in closed] == [
        (A, ["other"]),
        (B, ["fake"]),
    ]


def paused_day(instrument: InstrumentId, day: date) -> TradingSession | None:
    pause = (at(10, 0, day=day), at(11, 30, day=day))
    return TradingSession(
        "NSE", day, at(9, 15, day=day), at(12, 30, day=day), SessionKind.DR_DRILL, pause
    )


def test_a_pause_takes_no_ticks_and_ends_the_bars_before_it() -> None:
    rig = Rig(hours=paused_day)
    rig.hub.register_need(A, M5)
    rig.send(tick(at(9, 59, 1)))
    rig.run_to(at(10, 5))
    assert rig.names() == [(A, M1, at(10, 0)), (A, M5, at(10, 0))]

    rig.send(tick(at(10, 30)))
    assert rig.hub.out_of_session_ticks == 1

    rig.send(tick(at(11, 30, 1)))
    rig.run_to(at(11, 36))
    assert rig.names()[2:] == [(A, M1, at(11, 31)), (A, M5, at(11, 35))]
    assert [b.start_ts for b in rig.published[2:]] == [at(11, 30), at(11, 30)]


# --- Stored history (card P3-4) --------------------------------------------------------------

EARLIER = date(2026, 12, 31)
YESTERDAY = date(2027, 1, 1)


def minute(day: date, hour: int, at_minute: int, close: str = "100") -> BarEvent:
    start = at(hour, at_minute, day=day)
    end = start + timedelta(minutes=1)
    price = Decimal(close)
    return BarEvent(
        ts=end, instrument_id=A, timeframe=M1, open=price, high=price, low=price, close=price,
        volume=1, start_ts=start, end_ts=end,
    )


def two_days() -> list[BarEvent]:
    return [
        *(minute(EARLIER, 15, m, str(100 + m)) for m in range(18, 30)),
        *(minute(YESTERDAY, 9, m, str(200 + m)) for m in range(15, 27)),
    ]


def test_history_is_held_as_a_replay_of_those_days_would_be_and_publishes_nothing() -> None:
    kept: list[ClosedBar] = []
    rig = Rig()
    rig.hub = MarketDataHub(
        rig.clock, rig.bus, HubConfig(), session_for, on_closed=kept.append
    )
    published: list[BarEvent] = []
    rig.bus.subscribe(BarEvent, published.append)
    rig.hub.register_need(A, M5)
    rig.hub.load_history(two_days())
    rig.bus.dispatch_pending()
    assert published == [] and kept == []

    replayed: list[BarEvent] = []
    for day in (EARLIER, YESTERDAY):
        other = Rig(at(9, 0, day=day))
        other.hub.register_need(A, M5)
        other.bus.subscribe(BarEvent, replayed.append)
        for each in two_days():
            if each.start_ts.astimezone(EXCHANGE_TZ).date() == day:
                other.clock.advance_to(each.end_ts)
                other.bus.dispatch_pending()
                other.hub.on_bar(each)
        other.clock.advance_to(at(15, 31, day=day))
        other.bus.dispatch_pending()
    for timeframe in (M1, M5):
        assert list(rig.hub.bars(A, timeframe, 100)) == [
            b for b in replayed if b.timeframe == timeframe
        ]


def test_history_of_today_or_out_of_order_is_refused() -> None:
    with pytest.raises(ValueError):
        Rig().hub.load_history([minute(DAY, 9, 15)])
    with pytest.raises(ValueError):
        Rig().hub.load_history([minute(YESTERDAY, 9, 15), minute(EARLIER, 9, 15)])


def test_history_out_of_hours_or_without_a_price_is_counted_and_left_out() -> None:
    rig = Rig()
    rig.hub.load_history(
        [minute(YESTERDAY, 9, 0), minute(YESTERDAY, 9, 15, "0"), minute(YESTERDAY, 9, 16)]
    )
    assert (rig.hub.out_of_session_bars, rig.hub.bad_price_bars) == (1, 1)
    assert len(rig.hub.bars(A, M1, 10)) == 1


def test_history_comes_before_anything_live_and_only_once() -> None:
    ticked = Rig()
    ticked.hub.on_tick(tick(at(9, 16)))
    restored = Rig()
    restored.hub.restore([], [], at(9, 30))
    loaded = Rig()
    loaded.hub.load_history([minute(YESTERDAY, 9, 15)])
    for rig in (ticked, restored, loaded):
        with pytest.raises(RuntimeError):
            rig.hub.load_history([minute(YESTERDAY, 9, 16)])
    with pytest.raises(ValueError):
        loaded.hub.register_need(A, M5)
