"""The feature engine: warm-up, readiness and missing bars (card P3-4). All data is made up."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from trading.core.bus import InProcessEventBus
from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent, FeatureEvent, FeatureValue, SystemAlert
from trading.core.models import TradingSession
from trading.core.types import (
    InstrumentId,
    Need,
    SessionKind,
    Severity,
    Timeframe,
    feature_key,
)
from trading.features.engine import FeatureEngine
from trading.features.library.sma import Sma, sma_series
from trading.features.registry import FeatureRegistry

A = InstrumentId("NSE:AAA")
M1, M5 = Timeframe("1m"), Timeframe("5m")
FRI, MON, HOLIDAY, WED, MUHURAT, FRI2 = (date(2031, 1, d) for d in (3, 6, 7, 8, 9, 10))
PAUSED = date(2031, 1, 13)
SMA = feature_key(A, M5, "sma(3)")


def at(hour: int, minute: int, day: date = MON) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=EXCHANGE_TZ)


def session_for(instrument: InstrumentId, day: date) -> TradingSession | None:
    if day.weekday() >= 5 or day == HOLIDAY:
        return None
    if day == MUHURAT:
        return TradingSession(
            "NSE", day, at(18, 0, day), at(19, 0, day), SessionKind.MUHURAT
        )
    pause = (at(10, 0, day), at(11, 0, day)) if day == PAUSED else None
    return TradingSession("NSE", day, at(9, 15, day), at(15, 30, day), pause=pause)


def bar(start: datetime, timeframe: Timeframe = M5, close: int = 100) -> BarEvent:
    length = timedelta(minutes=int(timeframe[:-1]))
    price = Decimal(close)
    return BarEvent(
        ts=start + length, instrument_id=A, timeframe=timeframe, open=price, high=price + 2,
        low=price - 2, close=price, volume=0, start_ts=start, end_ts=start + length,
    )


def run(day: date, first: datetime | None = None, count: int = 75) -> list[BarEvent]:
    start = first or at(9, 15, day)
    return [bar(start + timedelta(minutes=5 * n), close=100 + n % 7) for n in range(count)]


class Rig:
    def __init__(self, *needs: Need, warmup_bars: int = 5) -> None:
        self.bus = InProcessEventBus(lambda fault: None)
        self.failures: list[str] = []
        self.engine = FeatureEngine(
            FeatureRegistry(needs or (Need(A, M5, ("sma(3)",)),)),
            self.bus,
            session_for,
            warmup_bars=warmup_bars,
            on_failure=self.failures.append,
        )
        self.events: list[FeatureEvent] = []
        self.bus.subscribe(FeatureEvent, self.events.append)

    def feed(self, *bars: BarEvent) -> list[FeatureEvent]:
        seen = len(self.events)
        for each in bars:
            self.engine.on_bar(each)
        self.bus.dispatch_pending()
        return self.events[seen:]

    def since(self, *bars: BarEvent) -> list[FeatureValue]:
        return [e.values[SMA]["bars_since_gap"] for e in self.feed(*bars)]


def history(*bars: BarEvent):  # type: ignore[no-untyped-def]
    def bars_of(instrument: InstrumentId, timeframe: Timeframe, n: int) -> Sequence[BarEvent]:
        found = [b for b in bars if (b.instrument_id, b.timeframe) == (instrument, timeframe)]
        return found[-n:]

    return bars_of


# --- Values and readiness --------------------------------------------------------------------


def test_an_event_holds_the_bar_and_the_values_of_its_series() -> None:
    rig = Rig()
    bars = run(MON, count=8)
    events = rig.feed(*bars)
    assert [e.bar for e in events] == bars
    assert [e.ts for e in events] == [b.end_ts for b in bars]
    assert [e.values[SMA]["value"] for e in events] == [
        v["value"] for v in sma_series(bars, 3)
    ]


def test_ready_takes_the_larger_of_the_feature_and_the_configured_warmup() -> None:
    rig = Rig(warmup_bars=5)
    assert [e.ready[SMA] for e in rig.feed(*run(MON, count=6))] == [False] * 4 + [True] * 2
    longer = Rig(Need(A, M5, ("sma(8)",)), warmup_bars=5)
    events = longer.feed(*run(MON, count=8))
    assert [e.ready[feature_key(A, M5, "sma(8)")] for e in events] == [False] * 7 + [True]


def test_another_series_and_a_dependency() -> None:
    rig = Rig(Need(A, M5, ("supertrend(2,3)",)))
    assert rig.feed(bar(at(9, 15), M1)) == []
    [event] = rig.feed(bar(at(9, 15)))
    assert set(event.values) == {
        feature_key(A, M5, "atr(2)"),
        feature_key(A, M5, "supertrend(2,3)"),
    }


def test_warm_up_publishes_nothing_and_leaves_the_state_of_a_full_run() -> None:
    bars = run(FRI) + run(MON)
    through = Rig(warmup_bars=100)
    through.feed(*bars)
    warmed = Rig(warmup_bars=100)
    warmed.engine.warm_up(history(*bars[:-1]), today=MON)
    assert warmed.events == []
    [event] = warmed.feed(bars[-1])
    assert event.values[SMA]["value"] == through.events[-1].values[SMA]["value"]
    assert event.ready[SMA]


def test_warm_up_is_refused_once_bars_have_been_taken() -> None:
    rig = Rig()
    rig.feed(bar(at(9, 15)))
    with pytest.raises(RuntimeError):
        rig.engine.warm_up(history(), today=MON)


def test_too_few_stored_bars_give_one_warning_with_the_counts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rig = Rig(Need(A, M5, ("sma(3)",)), Need(A, M1), warmup_bars=100)
    with caplog.at_level(logging.WARNING):
        rig.engine.warm_up(history(*run(FRI)), today=MON)
    [message] = [r.getMessage() for r in caplog.records]
    assert "NSE:AAA 5m: 75 of 100" in message and "NSE:AAA 1m: 0 of 100" in message
    assert not rig.engine.is_ready([Need(A, M5, ("sma(3)",))])


def test_days_without_stored_bars_are_named_once(caplog: pytest.LogCaptureFixture) -> None:
    rig = Rig(warmup_bars=100)  # reaches back from Wednesday into Friday
    with caplog.at_level(logging.WARNING):
        rig.engine.warm_up(history(*run(FRI), *run(WED)), today=FRI2)
    [message] = [r.getMessage() for r in caplog.records]
    # Monday between the two, and nothing else: not the weekend, holiday or Muhurat day.
    assert "1 regular day(s)" in message and "2031-01-06" in message
    assert "2031-01-07" not in message and "2031-01-09" not in message


# --- Missing bars ----------------------------------------------------------------------------


def test_bars_since_gap_counts_up_over_nights_weekends_holidays_and_muhurat_days() -> None:
    rig = Rig()
    bars = [*run(FRI), *run(MON), *run(WED), *run(FRI2), *run(PAUSED, count=9)]
    found = rig.since(*bars)
    assert found == list(range(len(bars)))


def test_a_pause_is_not_a_hole() -> None:
    rig = Rig()
    before = run(PAUSED, count=9)  # 09:15 to 10:00
    after = run(PAUSED, first=at(11, 0, PAUSED), count=3)
    assert rig.since(*before, *after) == list(range(12))


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (bar(at(9, 15)), bar(at(9, 25))),  # within a day
        (bar(at(15, 20, FRI)), bar(at(9, 15))),  # the last bar of a day is missing
        (bar(at(15, 25, FRI)), bar(at(9, 20))),  # the first bar of a day is missing
        (bar(at(15, 25)), bar(at(9, 15, FRI2))),  # a whole regular day
        (bar(at(9, 55, PAUSED)), bar(at(11, 5, PAUSED))),  # after a pause
    ],
)
def test_the_first_bar_after_a_hole_starts_at_nothing(first: BarEvent, second: BarEvent) -> None:
    rig = Rig()
    later = bar(second.end_ts)
    assert rig.since(first, second, later) == [0, 0, 1]


# --- The readiness gate ----------------------------------------------------------------------

Seen = list[tuple[BarEvent, Mapping[str, Mapping[str, FeatureValue]]]]


def gated(rig: Rig, *needs: Need) -> Seen:
    seen: Seen = []
    rig.bus.subscribe(
        FeatureEvent, rig.engine.gate(needs, lambda e, values: seen.append((e.bar, values)))
    )
    return seen


def minute_and_five() -> tuple[Need, Need]:
    return Need(A, M1, ("sma(2)",)), Need(A, M5, ("sma(3)",))


def test_a_strategy_gets_nothing_until_every_series_is_ready() -> None:
    needs = minute_and_five()
    rig = Rig(*needs, warmup_bars=3)
    seen = gated(rig, *needs)
    rig.feed(*(bar(at(9, 15) + timedelta(minutes=n), M1) for n in range(10)))
    assert seen == []
    rig.feed(*run(MON, count=2))
    assert seen == []
    third = bar(at(9, 25))
    rig.feed(third)
    assert [b for b, _ in seen] == [third]
    assert set(seen[0][1]) == {feature_key(A, M1, "sma(2)"), SMA}


def test_a_slower_value_is_the_last_one_delivered_never_a_later_one() -> None:
    """At 09:20 the 1m bar comes before the 5m bar (decisions 70 and 89)."""
    needs = minute_and_five()
    rig = Rig(*needs, warmup_bars=1)
    seen = gated(rig, *needs)
    fives = [bar(at(9, 15 + 5 * n), close=c) for n, c in enumerate((15, 10, 20, 90))]
    ones = [bar(at(9, 32) + timedelta(minutes=n), M1) for n in range(3)]
    rig.engine.warm_up(history(*fives[:3]), today=MON)
    rig.feed(ones[0], ones[1])
    rig.engine.on_bar(ones[2])  # ends 09:35
    rig.engine.on_bar(fives[3])  # ends 09:35 too, and is published after it
    rig.bus.dispatch_pending()
    at_the_minute = [values for b, values in seen if b == ones[2]]
    assert at_the_minute[0][SMA]["value"] == Decimal(15)  # of 15, 10 and 20, not of 90
    assert seen[-1][1][SMA]["value"] == Decimal(40)


def test_a_gate_made_after_the_warm_up_starts_with_its_values() -> None:
    needs = minute_and_five()
    rig = Rig(*needs, warmup_bars=3)
    minutes = [bar(at(15, 27, FRI) + timedelta(minutes=n), M1) for n in range(3)]
    rig.engine.warm_up(history(*run(FRI), *minutes), today=MON)
    seen = gated(rig, *needs)
    rig.feed(bar(at(9, 15), M1))
    assert len(seen) == 1 and SMA in seen[0][1]


def test_a_closed_gate_opens_after_one_more_bar_without_a_hole() -> None:
    rig = Rig(warmup_bars=3)
    need = Need(A, M5, ("sma(3)",))
    seen = gated(rig, need)
    rig.feed(*run(MON, count=4))
    assert len(seen) == 2
    rig.engine.close_gate()
    assert not rig.engine.is_ready([need])
    rig.feed(bar(at(9, 45)))  # two bars are missing before it
    assert len(seen) == 2
    rig.feed(bar(at(9, 50)))
    assert len(seen) == 3 and rig.engine.is_ready([need])


def test_ready_is_false_for_what_was_never_registered() -> None:
    rig = Rig(warmup_bars=1)
    rig.feed(*run(MON, count=3))
    assert rig.engine.is_ready([Need(A, M5, ("sma(3)",))])
    assert not rig.engine.is_ready([Need(A, M5, ("sma(4)",))])
    assert not rig.engine.is_ready([Need(A, M1)])


# --- A failing feature (card P3-5) -----------------------------------------------------------


def test_a_failing_feature_closes_the_gate_and_raises_one_alert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    need = Need(A, M5, ("sma(3)",))
    rig = Rig(need, warmup_bars=1)
    alerts: list[SystemAlert] = []
    rig.bus.subscribe(SystemAlert, alerts.append)
    seen: list[FeatureEvent] = []
    rig.bus.subscribe(FeatureEvent, rig.engine.gate([need], lambda event, _: seen.append(event)))
    bars = run(MON, count=6)
    rig.feed(*bars[:4])
    assert len(seen) == 2 and rig.engine.is_ready([need]) and not rig.engine.failed

    def broken(*_: object) -> None:
        raise ZeroDivisionError("made up")

    monkeypatch.setattr(Sma, "_step", broken)
    assert rig.feed(bars[4]) == []
    monkeypatch.undo()
    assert rig.feed(bars[5]) == []  # it stays failed for the rest of the run
    assert len(seen) == 2 and rig.engine.failed and not rig.engine.is_ready([need])
    [alert] = alerts
    assert (alert.severity, alert.ts) == (Severity.CRITICAL, bars[4].end_ts)
    assert rig.failures == [alert.message]


def test_another_feature_on_the_series_does_not_delay_what_is_ready() -> None:
    rig = Rig(Need(A, M5, ("sma(3)", "sma(8)")), warmup_bars=1)
    rig.feed(*run(MON, count=3))
    assert rig.engine.is_ready([Need(A, M5, ("sma(3)",))])
    assert not rig.engine.is_ready([Need(A, M5, ("sma(8)",))])
