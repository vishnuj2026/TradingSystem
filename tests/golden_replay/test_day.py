"""Golden replay of one made-up day (task card P2-7, milestone M2).

The day in `day/` is made up: it holds no broker data. The expected bars were worked out by
`day/reference.py`, which shares no code with the hub. If a test here fails, a change altered
the bars of a known day: do not regenerate the expected file without saying why.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from tests.golden_replay.day import features, generate, intents, reference

from trading.app.engine import Engine, RunStatus, build_engine
from trading.app.fakes import FakeNotifier
from trading.core.clock import EXCHANGE_TZ
from trading.core.config import RunConfig
from trading.core.events import (
    BarEvent,
    FeatureEvent,
    FeatureValue,
    OrderIntent,
    SystemAlert,
    TickEvent,
)
from trading.core.types import Need, Severity, Timeframe, feature_key
from trading.features.library.sma import Sma
from trading.hub.journal import FileJournal

FOLDER = Path(generate.__file__).parent
TIMEFRAMES = ("1m", "5m", "15m", "1h")
SPOT = generate.SPOT
GRACE = timedelta(milliseconds=1000)  # the default bar grace, which the replay runs with
MARGIN = timedelta(milliseconds=1100)  # the journal's batch wait (100 ms) and the bar grace


def at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2027, 1, 4, hour, minute, second, tzinfo=EXCHANGE_TZ)


@pytest.fixture(scope="module")
def ticks() -> list[TickEvent]:
    return reference.read_ticks(FOLDER / "ticks.csv")


def engine(ticks: list[TickEvent], folder: Path | None = None, **more: datetime) -> Engine:
    config = RunConfig.model_validate(
        {"mode": "backtest", "feed": {"name": "replay"}, "broker": {"name": "simulated"}}
    )
    built = build_engine(config, ticks=ticks, journal_dir=folder, **more)
    for instrument in generate.INSTRUMENTS:
        for timeframe in TIMEFRAMES[1:]:
            built.hub.register_need(instrument, Timeframe(timeframe))
    return built


def replay(
    ticks: list[TickEvent], folder: Path | None = None, **more: datetime
) -> tuple[Engine, list[BarEvent]]:
    built = engine(ticks, folder, **more)
    bars: list[BarEvent] = []
    built.bus.subscribe(BarEvent, bars.append, critical=True)
    built.start()
    assert built.status is RunStatus.FINISHED
    return built, bars


# --- The fixture -------------------------------------------------------------------------------


def test_the_fixture_says_it_is_made_up() -> None:
    names = ("ticks.csv", "expected_bars.csv", "expected_features.csv", "expected_intents.csv")
    for name in names:
        first = (FOLDER / name).read_bytes().split(b"\n", 1)[0]
        assert first.startswith(b"# MADE-UP DATA")
    assert "made up" in (FOLDER / "README.md").read_text(encoding="utf-8")


def test_the_generator_still_writes_the_committed_ticks() -> None:
    assert generate.ticks_csv() == (FOLDER / "ticks.csv").read_bytes()


def test_the_expected_bars_are_the_independent_calculation(ticks: list[TickEvent]) -> None:
    rows = reference.expected_bars(ticks, TIMEFRAMES, GRACE)
    assert reference.bars_csv(rows) == (FOLDER / "expected_bars.csv").read_bytes()


def test_the_day_holds_the_awkward_cases(ticks: list[TickEvent]) -> None:
    assert {t.instrument_id for t in ticks} == set(generate.INSTRUMENTS)
    assert [t.recv_ts for t in ticks] == sorted(t.recv_ts for t in ticks)
    assert not any(at(11, 0) <= t.ts < at(11, 1) for t in ticks)  # the quiet minute
    assert any(t.ts == at(10, 15) for t in ticks)  # on a boundary
    assert any(t.ts < at(9, 15) for t in ticks)
    assert any(t.ts == at(15, 30) for t in ticks)
    assert any(t.ts > at(15, 30) for t in ticks)
    inside = [t for t in ticks if at(9, 15) <= t.ts < at(15, 30)]
    minute_end = {t: t.ts.replace(second=0, microsecond=0) + timedelta(minutes=1) for t in inside}
    assert sum(t.recv_ts >= minute_end[t] + GRACE for t in inside) == 1  # late
    assert any(minute_end[t] <= t.recv_ts < minute_end[t] + GRACE for t in inside)


# --- The replay --------------------------------------------------------------------------------


def test_a_replay_gives_the_expected_bars(ticks: list[TickEvent]) -> None:
    run, bars = replay(ticks)
    assert reference.bars_csv(map(reference.row, bars)) == (
        FOLDER / "expected_bars.csv"
    ).read_bytes()
    assert {bar.source for bar in bars} == {generate.SOURCE}
    assert not any(bar.is_backfill for bar in bars)
    assert run.hub.late_ticks == 1
    assert run.hub.out_of_session_ticks == sum(
        not at(9, 15) <= t.ts < at(15, 30) for t in ticks
    )


def test_two_replays_give_identical_bars_in_the_same_order(ticks: list[TickEvent]) -> None:
    assert replay(ticks)[1] == replay(ticks)[1]


def test_the_planted_prices_are_in_the_right_bars(ticks: list[TickEvent]) -> None:
    _, bars = replay(ticks)
    spot = {(b.timeframe, b.start_ts): b for b in bars if b.instrument_id == SPOT}
    assert spot["1m", at(10, 15)].open == Decimal(generate.ON_BOUNDARY)
    assert spot["1m", at(10, 29)].low == Decimal(generate.WITHIN_GRACE)
    assert max(b.high for b in spot.values()) < Decimal(generate.LEFT_OUT)
    assert ("1m", at(11, 0)) not in spot
    assert spot["1h", at(15, 15)].end_ts == at(15, 30)  # the short last bar


@pytest.mark.parametrize(
    "cut",
    [at(11, 0, 45), at(13, 0, 30)],
    ids=["in the quiet minute", "in a busy minute"],
)
def test_a_restart_in_the_middle_gives_the_same_bars_outside_the_outage(
    tmp_path: Path, ticks: list[TickEvent], cut: datetime
) -> None:
    """The bars the outage touches are dropped (decisions 60 and 71); no bar differs."""
    _, whole = replay(ticks)
    stop = next(i for i, t in enumerate(ticks) if t.recv_ts >= cut)
    back = ticks[stop - 1].recv_ts
    _, before = replay(ticks[:stop], tmp_path)
    _, after = replay(ticks[stop:], tmp_path, resume_at=back)
    down = back - MARGIN
    kept = [b for b in whole if not (b.start_ts < back and b.end_ts > down)]
    assert before + after == kept
    lost = [b for b in whole if b not in kept]
    assert {b.instrument_id for b in lost} == set(generate.INSTRUMENTS)
    if cut == at(11, 0, 45):  # no minute bar exists there, so every 1m bar is kept
        assert {b.timeframe for b in lost} == {"5m", "15m", "1h"}


# --- Features (card P3-5) ----------------------------------------------------------------------

NEEDS = tuple(
    Need(instrument, Timeframe(timeframe), (features.SMA, features.EMA, features.TREND))
    for instrument in generate.INSTRUMENTS
    for timeframe in TIMEFRAMES
)


def with_features(ticks: list[TickEvent], **more: Any) -> tuple[Engine, list[FeatureEvent]]:
    config = RunConfig.model_validate(
        {
            "mode": "backtest",
            "feed": {"name": "replay"},
            "broker": {"name": "simulated"},
            "features": {"warmup_bars": 1},  # each feature's own warm-up decides
        }
    )
    built = build_engine(config, ticks=ticks, needs=NEEDS, **more)
    events: list[FeatureEvent] = []
    built.bus.subscribe(FeatureEvent, events.append, critical=True)
    return built, events


def test_the_expected_features_are_the_independent_calculation() -> None:
    assert features.expected_csv(FOLDER) == (FOLDER / "expected_features.csv").read_bytes()


def test_two_replays_give_the_committed_feature_events(ticks: list[TickEvent]) -> None:
    runs = []
    for _ in range(2):
        built, events = with_features(ticks)
        built.start()
        assert built.status is RunStatus.FINISHED
        runs.append(events)
    assert runs[0] == runs[1]
    assert features.features_csv(map(features.row, runs[0])) == (
        FOLDER / "expected_features.csv"
    ).read_bytes()
    assert all(e.ts == e.bar.end_ts for e in runs[0])


def test_a_slower_value_is_that_of_the_last_closed_bar(ticks: list[TickEvent]) -> None:
    built, events = with_features(ticks)
    one, five = (feature_key(SPOT, Timeframe(t), features.SMA) for t in ("1m", "5m"))
    seen: list[tuple[BarEvent, FeatureValue]] = []

    def handler(event: FeatureEvent, values: Mapping[str, Mapping[str, FeatureValue]]) -> None:
        if event.bar.timeframe == "1m":
            seen.append((event.bar, values[five]["value"]))

    needs = [
        Need(SPOT, Timeframe("1m"), (features.SMA,)),
        Need(SPOT, Timeframe("5m"), (features.SMA,)),
    ]
    assert built.features is not None
    built.bus.subscribe(FeatureEvent, built.features.gate(needs, handler), critical=False)
    built.start()
    fives = [e for e in events if e.bar.instrument_id == SPOT and e.bar.timeframe == "5m"]
    # Ready once the third 5m bar has closed, whatever else is computed on the series: from the
    # 09:31 bar to the 15:30 one, less the quiet minute.
    assert (seen[0][0].end_ts, len(seen)) == (at(9, 31), 359) and one != five
    for bar, value in seen:
        # At a boundary the 1m bar comes first, so it still sees the 5m bar before (decision 89).
        closed = [e for e in fives if e.bar.end_ts < bar.end_ts]
        assert value == closed[-1].values[five]["value"]


def test_a_failing_feature_engine_fails_the_run_but_not_the_hub_or_the_journal(
    tmp_path: Path, ticks: list[TickEvent], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise ZeroDivisionError("made up")

    _, whole = replay(ticks)
    monkeypatch.setattr(Sma, "_step", broken)
    notifier = FakeNotifier()
    built, events = with_features(ticks, journal_dir=tmp_path, notifier=notifier)
    bars: list[BarEvent] = []
    alerts: list[SystemAlert] = []
    built.bus.subscribe(BarEvent, bars.append, critical=True)
    built.bus.subscribe(SystemAlert, alerts.append, critical=True)
    built.start()
    assert built.status is RunStatus.FAILED
    assert events == [] and built.features is not None and not built.features.is_ready(NEEDS)
    assert bars == whole
    journaled = FileJournal(tmp_path, built.clock).replay(ticks[0].ts.date())
    assert sum(isinstance(e, TickEvent) for e in journaled) == len(ticks)
    [alert] = [a for a in alerts if a.severity is Severity.CRITICAL]
    assert list(notifier.messages) == [alert.message]


# --- The strategy (card P4-2) ------------------------------------------------------------------


def with_strategy(ticks: list[TickEvent]) -> list[reference.Row]:
    """The intents of one replay, with an empty portfolio: nothing fills."""
    params = {
        "instrument": SPOT, "underlying": "NIFTY", "timeframe": intents.TIMEFRAME,
        "period": 3, "multiplier": 2, "lots": 1, "expiry_rule": "weekly_nearest",
        "strike_rule": "ATM", "trade_both_sides": True,
        "entry_cutoff": intents.CUTOFF.strftime("%H:%M"), "exit_time": "15:15",
        "bars_after_gap": intents.BARS_AFTER_GAP,
    }
    config = RunConfig.model_validate(
        {
            "mode": "backtest",
            "feed": {"name": "replay"},
            "broker": {"name": "simulated"},
            "features": {"warmup_bars": 1},
            "strategies": [{"id": "trend", "type": "supertrend", "params": params}],
        }
    )
    built = build_engine(config, ticks=ticks, option_type_of=lambda _: None)  # no options here
    asked: list[OrderIntent] = []
    built.bus.subscribe(OrderIntent, asked.append, critical=True)
    built.start()
    assert built.status is RunStatus.FINISHED
    return [
        (i.ts.astimezone(EXCHANGE_TZ).isoformat(), i.intent_id, i.side.value, str(i.lots))
        for i in asked
    ]


def test_the_expected_intents_are_the_independent_calculation() -> None:
    assert intents.expected_csv(FOLDER) == (FOLDER / "expected_intents.csv").read_bytes()


def test_two_replays_give_the_committed_intents(ticks: list[TickEvent]) -> None:
    first = with_strategy(ticks)
    assert with_strategy(ticks) == first
    assert intents.intents_csv(first) == (FOLDER / "expected_intents.csv").read_bytes()
