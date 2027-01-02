"""The bar builder (card P2-1). Every price and time here is made up."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from trading.core.clock import EXCHANGE_TZ
from trading.core.events import TickEvent
from trading.core.models import TradingSession
from trading.core.types import BrokerName, InstrumentId, SessionKind, Timeframe
from trading.hub.bar_builder import BarBuilder, ClosedBar, bar_end

DAY = date(2031, 3, 3)
INDEX = InstrumentId("NSE:NIFTY50")
OTHER = InstrumentId("NSE:INDIAVIX")
ONE, FIVE, FIFTEEN, HOUR = (Timeframe(t) for t in ("1m", "5m", "15m", "1h"))
ZERODHA, DHAN = BrokerName("zerodha"), BrokerName("dhan")
MINUTE = timedelta(minutes=1)


def at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(DAY.year, DAY.month, DAY.day, hour, minute, second, tzinfo=EXCHANGE_TZ)


SESSION = TradingSession("NSE", DAY, at(9, 15), at(15, 30))


def tick(
    ts: datetime,
    price: str = "100",
    volume: int = 0,
    *,
    instrument: InstrumentId = INDEX,
    source: BrokerName = ZERODHA,
    bid: str | None = None,
    ask: str | None = None,
    oi: int | None = None,
) -> TickEvent:
    return TickEvent(
        ts=ts,
        instrument_id=instrument,
        price=Decimal(price),
        volume_delta=volume,
        bid=None if bid is None else Decimal(bid),
        ask=None if ask is None else Decimal(ask),
        open_interest=oi,
        recv_ts=ts,
        source=source,
    )


def feed(builder: BarBuilder, ticks: Sequence[TickEvent]) -> list[ClosedBar]:
    return [closed for one in ticks for closed in builder.on_tick(one)]


def of(closed: Sequence[ClosedBar], timeframe: Timeframe) -> list[ClosedBar]:
    return [c for c in closed if c.bar.timeframe == timeframe]


def ohlcv(closed: ClosedBar) -> tuple[Decimal, Decimal, Decimal, Decimal, int]:
    bar = closed.bar
    return bar.open, bar.high, bar.low, bar.close, bar.volume


# --- One-minute bars --------------------------------------------------------------------


def test_a_minute_bar_has_the_exact_values() -> None:
    builder = BarBuilder(SESSION)
    closed = feed(
        builder,
        [
            tick(at(9, 15, 1), "100.05", 3, bid="100", ask="100.10", oi=7),
            tick(at(9, 15, 20), "101.20", 0, oi=9),
            tick(at(9, 15, 40), "99.85", 5, bid="99.80", ask="99.90"),
            tick(at(9, 15, 59), "100.50", 2),
        ],
    )
    assert closed == []

    (only,) = builder.close_due(at(9, 16))

    assert ohlcv(only) == (
        Decimal("100.05"),
        Decimal("101.20"),
        Decimal("99.85"),
        Decimal("100.50"),
        10,
    )
    bar = only.bar
    assert (bar.instrument_id, bar.timeframe) == (INDEX, ONE)
    assert (bar.start_ts, bar.end_ts, bar.ts) == (at(9, 15), at(9, 16), at(9, 16))
    assert (bar.open_interest, bar.last_bid, bar.last_ask) == (
        9,
        Decimal("99.80"),
        Decimal("99.90"),
    )
    assert bar.source is ZERODHA
    assert only.sources == {ZERODHA}
    assert not bar.is_backfill


def test_a_tick_on_a_boundary_belongs_to_the_next_bar() -> None:
    builder = BarBuilder(SESSION)
    builder.on_tick(tick(at(9, 15, 30), "100", 1))

    (first,) = builder.on_tick(tick(at(9, 16), "200", 2))
    (second,) = builder.close_due(at(9, 17))

    assert ohlcv(first) == (Decimal(100), Decimal(100), Decimal(100), Decimal(100), 1)
    assert second.bar.start_ts == at(9, 16)
    assert ohlcv(second) == (Decimal(200), Decimal(200), Decimal(200), Decimal(200), 2)


def test_a_bar_closes_once() -> None:
    builder = BarBuilder(SESSION)
    builder.on_tick(tick(at(9, 15, 30)))

    assert builder.close_due(at(9, 15, 59)) == ()
    assert len(builder.close_due(at(9, 16))) == 1
    assert builder.close_due(at(9, 16)) == ()
    assert builder.on_tick(tick(at(9, 16, 1))) == ()


def test_the_time_of_a_utc_tick_is_placed_in_the_session() -> None:
    builder = BarBuilder(SESSION)
    builder.on_tick(tick(at(9, 15, 30).astimezone(UTC)))

    (only,) = builder.close_due(at(9, 16))

    assert only.bar.start_ts == at(9, 15)


def test_each_instrument_has_its_own_bar() -> None:
    builder = BarBuilder(SESSION)
    builder.on_tick(tick(at(9, 15, 1), "100"))
    builder.on_tick(tick(at(9, 15, 2), "15", instrument=OTHER))

    assert [c.bar.instrument_id for c in builder.on_tick(tick(at(9, 16, 1)))] == [INDEX]
    assert [c.bar.instrument_id for c in builder.close_due(at(9, 17))] == [OTHER, INDEX]


def test_a_bar_from_two_sources_names_both() -> None:
    builder = BarBuilder(SESSION, [FIVE])
    builder.on_tick(tick(at(9, 15, 1), source=ZERODHA))
    builder.on_tick(tick(at(9, 15, 2), source=DHAN))
    builder.on_tick(tick(at(9, 16, 2), source=ZERODHA))

    closed = builder.close_due(at(9, 20))

    five = of(closed, FIVE)[0]
    assert five.sources == {ZERODHA, DHAN}
    assert five.bar.source is ZERODHA


# --- Higher timeframes ------------------------------------------------------------------


def day_of_ticks() -> list[TickEvent]:
    """Two ticks a minute over the session, with gaps, from a fixed formula."""
    ticks = []
    for n in range(375):
        if n % 11 == 3 or 30 <= n < 40:  # single empty minutes and a long gap
            continue
        start = SESSION.open + n * MINUTE
        for second in (5, 35):
            price = 1000 + (n * 7 + second) % 23 - (n % 5)
            ticks.append(
                tick(start + timedelta(seconds=second), str(price), n % 4, oi=n, bid=str(price - 1))
            )
    return ticks


def test_higher_bars_match_the_minute_bars_grouped_from_the_open() -> None:
    builder = BarBuilder(SESSION, [FIVE, FIFTEEN, HOUR])
    closed = feed(builder, day_of_ticks())
    closed += builder.close_due(SESSION.close)
    minutes = of(closed, ONE)
    assert len(minutes) > 300

    for timeframe, length in ((FIVE, 5), (FIFTEEN, 15), (HOUR, 60)):
        groups: dict[int, list[ClosedBar]] = {}
        for one in minutes:
            slot = (one.bar.start_ts - SESSION.open) // (length * MINUTE)
            groups.setdefault(slot, []).append(one)
        expected = [
            (
                SESSION.open + slot * length * MINUTE,
                min(SESSION.open + (slot + 1) * length * MINUTE, SESSION.close),
                rows[0].bar.open,
                max(r.bar.high for r in rows),
                min(r.bar.low for r in rows),
                rows[-1].bar.close,
                sum(r.bar.volume for r in rows),
                rows[-1].bar.open_interest,
                rows[-1].bar.last_bid,
            )
            for slot, rows in sorted(groups.items())
        ]
        got = [
            (
                c.bar.start_ts,
                c.bar.end_ts,
                c.bar.open,
                c.bar.high,
                c.bar.low,
                c.bar.close,
                c.bar.volume,
                c.bar.open_interest,
                c.bar.last_bid,
            )
            for c in of(closed, timeframe)
        ]
        assert got == expected


def test_a_tick_past_the_slot_closes_the_minute_then_the_higher_bar() -> None:
    builder = BarBuilder(SESSION, [FIVE])
    builder.on_tick(tick(at(9, 19, 30)))

    closed = builder.on_tick(tick(at(9, 20, 30)))

    assert [(c.bar.timeframe, c.bar.end_ts) for c in closed] == [
        (ONE, at(9, 20)),
        (FIVE, at(9, 20)),
    ]


def test_the_last_hour_bar_is_short() -> None:
    builder = BarBuilder(SESSION, [HOUR])
    builder.on_tick(tick(at(15, 29, 59)))

    closed = builder.close_due(SESSION.close)

    hour = of(closed, HOUR)[0].bar
    assert (hour.start_ts, hour.end_ts) == (at(15, 15), at(15, 30))


def test_a_later_special_session_aligns_to_its_own_open() -> None:
    special = TradingSession("NSE", DAY, at(18, 0), at(19, 0))
    builder = BarBuilder(special, [FIFTEEN])
    builder.on_tick(tick(at(18, 16)))

    closed = builder.close_due(at(18, 30))

    assert of(closed, FIFTEEN)[0].bar.start_ts == at(18, 15)


def test_no_tick_means_no_bar() -> None:
    builder = BarBuilder(SESSION, [FIVE])
    closed = feed(builder, [tick(at(9, 15, 1)), tick(at(9, 30, 1))])
    closed += builder.close_due(at(9, 35))

    assert [c.bar.start_ts for c in of(closed, ONE)] == [at(9, 15), at(9, 30)]
    assert [c.bar.start_ts for c in of(closed, FIVE)] == [at(9, 15), at(9, 30)]


# --- Ticks that make no bar -------------------------------------------------------------


def test_ticks_outside_the_session_are_counted_and_make_no_bar() -> None:
    builder = BarBuilder(SESSION)
    outside = [
        tick(at(9, 14, 59)),
        tick(at(15, 30)),
        tick(at(15, 31)),
        tick(at(10, 0) - timedelta(days=1)),
        tick(at(10, 0) + timedelta(days=1)),
    ]

    assert feed(builder, outside) == []
    assert builder.close_due(SESSION.close) == ()
    assert builder.out_of_session_ticks == 5
    assert builder.late_ticks == 0


@pytest.mark.parametrize("price", ["0", "-1", "NaN", "Infinity"])
def test_a_tick_without_a_positive_price_is_counted(price: str) -> None:
    builder = BarBuilder(SESSION)
    builder.on_tick(tick(at(9, 15, 1), price))

    assert builder.close_due(at(9, 16)) == ()
    assert builder.bad_price_ticks == 1


def test_a_late_tick_changes_no_bar() -> None:
    builder = BarBuilder(SESSION, [FIVE])
    builder.on_tick(tick(at(9, 15, 30), "100", 1))
    builder.on_tick(tick(at(9, 16, 30), "101", 1))  # closes 09:15

    assert builder.on_tick(tick(at(9, 15, 59), "500", 50)) == ()
    closed = builder.close_due(at(9, 20))

    assert builder.late_ticks == 1
    assert ohlcv(of(closed, FIVE)[0]) == (
        Decimal(100),
        Decimal(101),
        Decimal(100),
        Decimal(101),
        2,
    )


def test_a_minute_the_timer_passed_is_closed_even_if_empty() -> None:
    builder = BarBuilder(SESSION)
    builder.close_due(at(9, 20))

    assert builder.on_tick(tick(at(9, 19, 59), instrument=OTHER)) == ()
    assert builder.close_due(at(9, 25)) == ()
    assert builder.late_ticks == 1


def test_a_timer_call_inside_a_minute_does_not_close_that_minute() -> None:
    builder = BarBuilder(SESSION)
    builder.close_due(at(9, 20, 30))
    builder.on_tick(tick(at(9, 20, 10)))

    assert builder.late_ticks == 0
    assert len(builder.close_due(at(9, 21))) == 1


def test_an_older_tick_inside_the_forming_bar_is_not_late() -> None:
    builder = BarBuilder(SESSION)
    builder.on_tick(tick(at(9, 15, 30), "100"))
    builder.on_tick(tick(at(9, 15, 10), "90"))

    (only,) = builder.close_due(at(9, 16))

    assert builder.late_ticks == 0
    assert (only.bar.open, only.bar.low, only.bar.close) == (100, 90, 90)  # arrival order


# --- Determinism and state --------------------------------------------------------------


def test_the_same_ticks_give_the_same_bars() -> None:
    def once() -> list[ClosedBar]:
        builder = BarBuilder(SESSION, [FIVE, HOUR])
        return feed(builder, day_of_ticks()) + list(builder.close_due(SESSION.close))

    assert once() == once()


def test_the_state_stays_bounded() -> None:
    builder = BarBuilder(SESSION, [FIVE, FIFTEEN])
    for one in day_of_ticks():
        builder.on_tick(one)
        assert builder.open_bars <= 3

    builder.close_due(SESSION.close)

    assert builder.open_bars == 0


# --- Start stamp to end stamp -----------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "timeframe", "end"),
    [
        (at(9, 15), ONE, at(9, 16)),
        (at(15, 29), ONE, at(15, 30)),
        (at(9, 20), FIVE, at(9, 25)),
        (at(14, 15), HOUR, at(15, 15)),
        (at(15, 15), HOUR, at(15, 30)),
    ],
)
def test_bar_end_gives_the_end_of_a_bar(
    start: datetime, timeframe: Timeframe, end: datetime
) -> None:
    assert bar_end(start, timeframe, SESSION) == end
    assert bar_end(start.astimezone(UTC), timeframe, SESSION) == end


@pytest.mark.parametrize(
    ("start", "timeframe"),
    [
        (at(9, 14), ONE),
        (at(15, 30), ONE),
        (at(9, 15, 30), ONE),
        (at(9, 16), FIVE),
        (at(9, 15) + timedelta(days=1), ONE),
        (at(9, 15), Timeframe("1d")),
        (at(9, 15), Timeframe("0m")),
        (at(9, 15), Timeframe("m")),
        (at(9, 15).replace(tzinfo=None), ONE),
    ],
)
def test_bar_end_refuses_what_is_not_the_start_of_a_bar(
    start: datetime, timeframe: Timeframe
) -> None:
    with pytest.raises(ValueError):
        bar_end(start, timeframe, SESSION)


def test_built_bars_and_start_stamped_candles_agree() -> None:
    builder = BarBuilder(SESSION, [HOUR])
    builder.on_tick(tick(at(15, 29, 10)))

    closed = builder.close_due(SESSION.close)

    for one in closed:
        bar = one.bar
        assert bar_end(bar.start_ts, bar.timeframe, SESSION) == bar.end_ts
    assert of(closed, ONE)[0].bar.start_ts == at(15, 29)


def test_an_unusable_timeframe_is_refused_at_once() -> None:
    with pytest.raises(ValueError):
        BarBuilder(SESSION, [Timeframe("1d")])


# --- A session with a pause -------------------------------------------------------------

PAUSED = TradingSession(
    "NSE", DAY, at(9, 15), at(12, 30), SessionKind.DR_DRILL, (at(10, 0), at(11, 30))
)


@pytest.mark.parametrize("ts", [at(10, 0), at(10, 45), at(11, 29, 59)])
def test_a_tick_in_the_pause_is_outside_the_session(ts: datetime) -> None:
    builder = BarBuilder(PAUSED)
    assert builder.on_tick(tick(ts)) == ()
    assert (builder.out_of_session_ticks, builder.open_bars) == (1, 0)


def test_bars_end_at_the_pause_and_each_window_aligns_to_its_own_open() -> None:
    builder = BarBuilder(PAUSED, (HOUR,))
    closed = feed(builder, [tick(at(9, 59, 30)), tick(at(11, 30)), tick(at(12, 29, 59))])
    closed += builder.close_due(at(12, 30))

    hours = [(c.bar.start_ts, c.bar.end_ts) for c in of(closed, HOUR)]
    assert hours == [(at(9, 15), at(10, 0)), (at(11, 30), at(12, 30))]


def test_the_timer_closes_the_last_bar_before_the_pause() -> None:
    builder = BarBuilder(PAUSED, (FIFTEEN,))
    builder.on_tick(tick(at(9, 59, 30)))

    closed = builder.close_due(at(10, 0))

    assert [(c.bar.timeframe, c.bar.end_ts) for c in closed] == [
        (ONE, at(10, 0)),
        (FIFTEEN, at(10, 0)),
    ]
    assert builder.open_bars == 0


def test_a_tick_from_before_the_pause_is_late_once_the_timer_has_passed_into_it() -> None:
    builder = BarBuilder(PAUSED)
    builder.on_tick(tick(at(9, 20)))
    builder.close_due(at(10, 40))

    assert builder.on_tick(tick(at(9, 59, 30), instrument=OTHER)) == ()
    assert builder.late_ticks == 1


@pytest.mark.parametrize(
    ("start", "timeframe", "end"),
    [
        (at(9, 15), HOUR, at(10, 0)),
        (at(9, 45), FIFTEEN, at(10, 0)),
        (at(11, 30), ONE, at(11, 31)),
        (at(11, 30), HOUR, at(12, 30)),
        (at(11, 30), FIFTEEN, at(11, 45)),
    ],
)
def test_bar_end_in_a_session_with_a_pause(
    start: datetime, timeframe: Timeframe, end: datetime
) -> None:
    assert bar_end(start, timeframe, PAUSED) == end


@pytest.mark.parametrize(
    ("start", "timeframe"), [(at(10, 0), ONE), (at(11, 15), HOUR), (at(10, 15), HOUR)]
)
def test_no_bar_starts_in_a_pause(start: datetime, timeframe: Timeframe) -> None:
    with pytest.raises(ValueError, match="not the start"):
        bar_end(start, timeframe, PAUSED)
