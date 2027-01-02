"""ReplayFeed driving SimClock, and 1m bars as hub input (task card P2-5). All data is made up."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from tests.test_hub import M1, M5, A, B, C, Rig, at, tick
from tests.test_parquet import record
from trading.app.engine import Engine, RunStatus, build_engine
from trading.core.clock import SimClock
from trading.core.config import RunConfig
from trading.core.events import BarEvent, TickEvent
from trading.core.models import StoredBar
from trading.core.types import BarDataset, BrokerName, FeedState, InstrumentId, Timeframe
from trading.feeds.replay import (
    ReplayError,
    ReplayFeed,
    ReplaySource,
    stored_bars,
    stored_ticks,
    tick_events,
)
from trading.storage.parquet import ParquetMarketDataStore

DAY = date(2027, 1, 4)  # a Monday in the 2027 calendar
NEXT_DAY = date(2027, 1, 5)
HISTORY = BarDataset.BROKER_HISTORY
SOURCE = BrokerName("fake")
INSTRUMENTS = {i: record(str(i)) for i in (A, B, C)}


def clock(start: datetime | None = None) -> SimClock:
    return SimClock(start or at(9, 15), lambda *_: None, lambda: False, lambda: None)


def play(feed: ReplayFeed, wanted: Iterable[InstrumentId]) -> list[TickEvent | BarEvent]:
    async def run() -> list[TickEvent | BarEvent]:
        await feed.connect()
        await feed.subscribe(list(wanted))
        found = [event async for event in feed.events()]
        await feed.close()
        return found

    return asyncio.run(run())


def minute_bar(
    instrument: InstrumentId, minute: int, price: int = 100, day: date = DAY
) -> BarEvent:
    start = at(9, 15, day=day) + timedelta(minutes=minute)
    end = start + timedelta(minutes=1)
    return BarEvent(
        ts=end,
        instrument_id=instrument,
        timeframe=M1,
        open=Decimal(price),
        high=Decimal(price + 2),
        low=Decimal(price - 1),
        close=Decimal(price + 1),
        volume=10,
        start_ts=start,
        end_ts=end,
        source=SOURCE,
        is_backfill=True,
    )


def stored(root: Path, bars: list[BarEvent]) -> ParquetMarketDataStore:
    store = ParquetMarketDataStore(root)
    days = sorted({b.start_ts.date() for b in bars})
    for day in days:
        of_day = [StoredBar(b, frozenset({SOURCE})) for b in bars if b.start_ts.date() == day]
        store.write_bars(HISTORY, day, of_day, INSTRUMENTS)
    return store


def engine(source: ReplaySource, wanted: Iterable[InstrumentId]) -> Engine:
    config = RunConfig.model_validate(
        {"mode": "backtest", "feed": {"name": "replay"}, "broker": {"name": "simulated"}}
    )
    return build_engine(config, source=source, instruments=tuple(wanted))


def published(run: Engine) -> list[BarEvent]:
    return [e for e in run.journal.events if isinstance(e, BarEvent)]


def names(bars: list[BarEvent]) -> list[tuple[str, str, datetime]]:
    return [(b.instrument_id, b.timeframe, b.end_ts) for b in bars]


# --- The feed -----------------------------------------------------------------------------


def test_the_clock_follows_arrival_and_never_goes_backwards() -> None:
    late = dataclasses.replace(tick(at(9, 15, 1), B), recv_ts=at(9, 15, 2))
    ticks = [tick(at(9, 15, 5)), late, tick(at(9, 15, 7))]
    sim = clock()
    feed = ReplayFeed(tick_events(ticks), sim)
    seen: list[datetime] = []

    async def run() -> None:
        await feed.connect()
        await feed.subscribe([A, B])
        async for _ in feed.events():
            seen.append(sim.now())

    asyncio.run(run())
    assert seen == [at(9, 15, 5), at(9, 15, 5), at(9, 15, 7)]


def test_a_timer_due_before_an_event_runs_before_it() -> None:
    sim = clock()
    order: list[str] = []
    sim.call_at(at(9, 15, 2), lambda: order.append("timer at 2"))
    sim.call_at(at(9, 15, 3), lambda: order.append("timer at 3"))
    feed = ReplayFeed(
        tick_events([tick(at(9, 15, 1)), tick(at(9, 15, 3))]),
        sim,
        dispatch=lambda: order.append("dispatched"),
    )

    async def run() -> None:
        await feed.connect()
        await feed.subscribe([A])
        async for event in feed.events():
            order.append(f"tick at {event.ts.second}")

    asyncio.run(run())
    assert order == [
        "tick at 1",
        "timer at 2",
        "dispatched",
        "timer at 3",
        "dispatched",
        "tick at 3",
    ]


def test_unsubscribed_instruments_are_not_delivered() -> None:
    ticks = [tick(at(9, 15, 1), A), tick(at(9, 15, 2), B), tick(at(9, 15, 3), C)]
    feed = ReplayFeed(tick_events(ticks), clock())
    assert [e.instrument_id for e in play(feed, [A, C])] == [A, C]


def test_unsubscribing_stops_delivery_during_the_day() -> None:
    feed = ReplayFeed(tick_events([tick(at(9, 15, 1), A), tick(at(9, 15, 2), B)]), clock())

    async def run() -> list[InstrumentId]:
        await feed.connect()
        await feed.subscribe([A, B])
        found = []
        async for event in feed.events():
            found.append(event.instrument_id)
            await feed.unsubscribe([B])
        return found

    assert asyncio.run(run()) == [A]


def test_health_is_connected_between_connect_and_close() -> None:
    feed = ReplayFeed(tick_events([]), clock())

    async def run() -> None:
        assert feed.health().state is FeedState.DISCONNECTED
        await feed.connect()
        assert feed.health().state is FeedState.CONNECTED
        await feed.close()
        assert feed.health().state is FeedState.DISCONNECTED

    asyncio.run(run())


def test_events_before_connect_are_refused() -> None:
    feed = ReplayFeed(tick_events([]), clock())

    async def run() -> None:
        async for _ in feed.events():
            pass

    with pytest.raises(ReplayError, match="connect"):
        asyncio.run(run())


def test_stored_bars_of_one_instant_come_by_instrument(tmp_path: Path) -> None:
    bars = [minute_bar(B, 0), minute_bar(A, 1), minute_bar(A, 0), minute_bar(B, 1)]
    store = stored(tmp_path, bars)
    sim = clock()
    found = play(ReplayFeed(stored_bars(store, HISTORY, [DAY]), sim), [A, B])
    assert [(e.instrument_id, e.ts) for e in found] == [
        (A, at(9, 16)),
        (B, at(9, 16)),
        (A, at(9, 17)),
        (B, at(9, 17)),
    ]
    assert sim.now() == at(9, 17)


@pytest.mark.parametrize("kind", ["bars", "ticks"])
@pytest.mark.parametrize("wanted", [[A], [C]])
def test_a_missing_or_empty_day_is_an_error(
    tmp_path: Path, kind: str, wanted: list[InstrumentId]
) -> None:
    """[A] has data on DAY only; [C] has none at all."""
    store = stored(tmp_path, [minute_bar(A, 0)])
    store.write_ticks(DAY, [tick(at(9, 15, 1))], INSTRUMENTS)
    days = [DAY, NEXT_DAY]
    source = stored_bars(store, HISTORY, days) if kind == "bars" else stored_ticks(store, days)
    missing = NEXT_DAY if wanted == [A] else DAY
    with pytest.raises(ReplayError, match=missing.isoformat()):
        play(ReplayFeed(source, clock()), wanted)


def test_no_days_at_all_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="no days"):
        stored_ticks(ParquetMarketDataStore(tmp_path), [])


# --- Through the engine -------------------------------------------------------------------


def a_day_of_bars(day: date = DAY) -> list[BarEvent]:
    """A has twelve minutes with one missing; B starts later and ends earlier."""
    a = [minute_bar(A, m, 100 + m, day) for m in range(12) if m != 7]
    b = [minute_bar(B, m, 200 - m, day) for m in range(2, 10)]
    return a + b


def replay_bars(store: ParquetMarketDataStore, days: list[date]) -> Engine:
    run = engine(stored_bars(store, HISTORY, days), [A, B])
    run.hub.register_need(A, M5)
    run.start()
    assert run.status is RunStatus.FINISHED
    return run


def test_two_replays_of_a_stored_day_give_identical_bars_in_identical_order(
    tmp_path: Path,
) -> None:
    store = stored(tmp_path, a_day_of_bars())
    first = published(replay_bars(store, [DAY]))
    assert first == published(replay_bars(store, [DAY]))
    assert [b for b in first if b.timeframe == M1] == sorted(
        a_day_of_bars(), key=lambda b: (b.end_ts, b.instrument_id)
    )
    assert names(first)[:2] == [(A, M1, at(9, 16)), (A, M1, at(9, 17))]
    # Together: lower timeframe first, then by instrument (decision 70).
    assert [(i, t) for i, t, end in names(first) if end == at(9, 20)] == [
        (A, M1),
        (B, M1),
        (A, M5),
        (B, M5),
    ]


def test_higher_bars_are_built_from_the_stored_minutes(tmp_path: Path) -> None:
    run = replay_bars(stored(tmp_path, a_day_of_bars()), [DAY])
    five = run.hub.bars(A, M5, 10)
    assert [b.end_ts for b in five] == [at(9, 20), at(9, 25)]  # 09:25-09:30 is still forming
    first, second = five
    assert (first.open, first.high, first.low, first.close, first.volume) == (
        Decimal(100),
        Decimal(106),
        Decimal(99),
        Decimal(105),
        50,
    )
    assert (second.open, second.close, second.volume) == (Decimal(105), Decimal(110), 40)
    assert first.is_backfill


def test_the_last_bar_of_the_data_is_published(tmp_path: Path) -> None:
    run = replay_bars(stored(tmp_path, [minute_bar(A, 0)]), [DAY])
    assert names(published(run)) == [(A, M1, at(9, 16))]


def test_two_stored_days_replay_one_after_the_other(tmp_path: Path) -> None:
    store = stored(tmp_path, a_day_of_bars() + a_day_of_bars(NEXT_DAY))
    run = engine(stored_bars(store, HISTORY, [DAY, NEXT_DAY]), [A, B])
    bars: list[BarEvent] = []  # the fake journal is too small to keep two days of heartbeats
    run.bus.subscribe(BarEvent, bars.append, critical=True)
    run.start()
    days = [b.start_ts.astimezone(at(9, 15).tzinfo).date() for b in bars]
    assert days == sorted(days) and set(days) == {DAY, NEXT_DAY}
    assert len([b for b in bars if b.timeframe == M1]) == 2 * len(a_day_of_bars())


def recorded_ticks() -> list[TickEvent]:
    """In arrival order: a quiet bar closed by the timer, then a tick too late for it."""
    late = dataclasses.replace(tick(at(9, 15, 59), price="150"), recv_ts=at(9, 16, 3))
    slow = dataclasses.replace(tick(at(9, 16, 10), B, price="52"), recv_ts=at(9, 16, 10.5))
    return [
        tick(at(9, 15, 1), price="100"),
        tick(at(9, 15, 2), B, price="50"),
        late,
        slow,
        tick(at(9, 17, 0), price="101"),
        tick(at(9, 20, 5), price="102"),
    ]


def test_replaying_recorded_ticks_gives_the_bars_of_the_live_style_run(tmp_path: Path) -> None:
    live = Rig(at(9, 15))
    live.hub.register_need(A, M5)
    for one in recorded_ticks():
        live.run_to(one.recv_ts)
        live.bus.publish(one)
        live.bus.dispatch_pending()
    assert live.hub.late_ticks == 1

    store = ParquetMarketDataStore(tmp_path)
    store.write_ticks(DAY, recorded_ticks(), INSTRUMENTS)
    run = engine(stored_ticks(store, [DAY]), [A, B])
    run.hub.register_need(A, M5)
    run.start()
    assert run.status is RunStatus.FINISHED
    assert run.hub.late_ticks == 1
    assert published(run) == live.published
    assert run.clock.now() == at(9, 20, 5)


# --- The hub takes 1m bars ----------------------------------------------------------------


def feed_bar(rig: Rig, bar: BarEvent) -> None:
    rig.run_to(max(bar.end_ts, rig.clock.now()))
    rig.hub.on_bar(bar)
    rig.bus.dispatch_pending()


def test_a_bar_input_is_published_once_and_leaves_no_latest_tick() -> None:
    rig = Rig(at(9, 15))
    feed_bar(rig, minute_bar(A, 0))
    assert rig.published == []  # it waits for the others of its minute
    rig.run_to(at(9, 16, 2))
    assert rig.published == [minute_bar(A, 0)]
    assert rig.hub.bars(A, M1, 5) == (minute_bar(A, 0),)
    assert rig.hub.latest(A) is None


def test_bars_of_one_minute_are_not_late_for_each_other_with_no_grace() -> None:
    rig = Rig(at(9, 15), bar_grace_ms=0)
    for one in (minute_bar(A, 0), minute_bar(B, 0), minute_bar(A, 1), minute_bar(B, 1)):
        feed_bar(rig, one)
    rig.run_to(at(9, 18))
    assert len(rig.published) == 4 and rig.hub.late_bars == 0


@pytest.mark.parametrize("grace_ms", [0, 1000])
def test_ticks_and_stored_bars_in_one_run_keep_the_tick_grace_and_the_bar_delay(
    grace_ms: int,
) -> None:
    rig = Rig(at(9, 15), bar_grace_ms=grace_ms)
    grace = timedelta(milliseconds=grace_ms)
    delay = max(grace, timedelta(microseconds=1))
    assert (rig.hub.tick_grace, rig.hub.bar_delay) == (grace, delay)
    feed_bar(rig, minute_bar(A, 0))
    rig.send(tick(at(9, 16, 5), B))
    feed_bar(rig, minute_bar(A, 1))
    rig.run_to(at(9, 17, 2))
    assert (rig.hub.tick_grace, rig.hub.bar_delay) == (grace, delay)  # neither has changed
    assert [(b.instrument_id, b.end_ts) for b in rig.published] == [
        (A, at(9, 16)),
        (A, at(9, 17)),
        (B, at(9, 17)),
    ]
    assert (rig.hub.late_bars, rig.hub.late_ticks) == (0, 0)


def test_a_repeated_or_older_bar_is_counted_and_changes_nothing() -> None:
    rig = Rig(at(9, 15))
    feed_bar(rig, minute_bar(A, 1))
    feed_bar(rig, minute_bar(A, 1, price=999))  # the same minute, still held
    feed_bar(rig, minute_bar(A, 0))  # older than the held one
    rig.run_to(at(9, 19))
    feed_bar(rig, minute_bar(A, 1, price=999))  # after it was closed
    rig.run_to(at(9, 25))
    assert rig.published == [minute_bar(A, 1)]
    assert rig.hub.late_bars == 3


@pytest.mark.parametrize(
    "bar",
    [
        minute_bar(A, -1),  # before the open
        minute_bar(A, 375),  # after the close
        dataclasses.replace(
            minute_bar(A, 0), start_ts=at(9, 15, 30), end_ts=at(9, 16, 30), ts=at(9, 16, 30)
        ),
        dataclasses.replace(minute_bar(A, 0), end_ts=at(9, 17), ts=at(9, 17)),
        minute_bar(A, 0, day=NEXT_DAY),  # not the clock's day
    ],
)
def test_a_bar_that_is_not_a_minute_of_the_session_is_counted(bar: BarEvent) -> None:
    rig = Rig(at(9, 10))
    rig.hub.on_bar(bar)
    rig.run_to(at(16, 0))
    assert rig.published == []
    assert rig.hub.out_of_session_bars == 1


@pytest.mark.parametrize("price", ["0", "-1", "NaN", "Infinity"])
def test_a_bar_with_a_bad_price_is_counted(price: str) -> None:
    rig = Rig(at(9, 15))
    feed_bar(rig, dataclasses.replace(minute_bar(A, 0), low=Decimal(price)))
    rig.run_to(at(9, 18))
    assert rig.published == []
    assert rig.hub.bad_price_bars == 1


def test_only_minute_bars_are_taken() -> None:
    rig = Rig(at(9, 15))
    with pytest.raises(ValueError, match="1m"):
        rig.hub.on_bar(dataclasses.replace(minute_bar(A, 0), timeframe=Timeframe("5m")))


def test_a_failure_while_taking_a_bar_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = stored(tmp_path, a_day_of_bars())
    run = engine(stored_bars(store, HISTORY, [DAY]), [A, B])

    def broken(bar: BarEvent) -> None:
        raise RuntimeError("the hub broke")

    monkeypatch.setattr(run.hub, "on_bar", broken)
    run.start()
    assert run.status is RunStatus.FAILED
    assert published(run) == []
