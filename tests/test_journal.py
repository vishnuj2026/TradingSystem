"""Journal writer and restart replay (task card P2-3). All data is made up."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import subprocess
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.test_hub import DAY, M1, M5, MS, A, B, Rig, at, tick
from trading.app.engine import Engine, RunStatus, build_engine
from trading.app.fakes import FAKE_INSTRUMENT, FakeNotifier, fake_ticks
from trading.core.config import RunConfig
from trading.core.events import BarEvent, SystemAlert, TickEvent
from trading.core.interfaces import Journal
from trading.core.types import BrokerName, Severity
from trading.hub import journal as journal_module
from trading.hub.journal import FileJournal, JournalError

REPOSITORY = Path(__file__).resolve().parents[1]
MARGIN = 1100 * MS  # the batch wait (100 ms) and the default bar grace (1,000 ms)


def files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


class JournalRig(Rig):
    """A hub rig whose ticks also go to a file journal, before the hub, as in the engine."""

    def __init__(self, folder: Path, start: datetime | None = None) -> None:
        super().__init__(start)
        self.journal = FileJournal(folder, self.clock)
        self.bus.subscribe(TickEvent, self.journal.append, critical=True)
        self.hub.register_need(A, M5)

    def restore(self) -> None:
        now = self.clock.now()
        replayed = (e for e in self.journal.replay(DAY) if isinstance(e, TickEvent))
        gap = self.hub.restore(replayed, self.journal.gaps(DAY), now)
        if gap is not None:
            self.journal.record_gap(*gap)


def state(rig: Rig) -> dict[str, Any]:
    return {
        "latest": [rig.hub.latest(i) for i in (A, B)],
        "recent": [list(rig.hub.recent(i, 1000)) for i in (A, B)],
        "bars": [list(rig.hub.bars(i, t, 500)) for i in (A, B) for t in (M1, M5)],
    }


# --- The journal on its own -------------------------------------------------------------


def a_full_tick() -> TickEvent:
    return TickEvent(
        ts=at(9, 15, 1.5),
        instrument_id=A,
        price=Decimal("123.4500"),
        volume_delta=3,
        cumulative_volume=10,
        bid=Decimal("123.40"),
        ask=Decimal("123.50"),
        bid_qty=5,
        ask_qty=7,
        open_interest=11,
        recv_ts=at(9, 15, 1.75),
        source=BrokerName("fake"),
    )


def test_it_is_a_journal() -> None:
    assert issubclass(FileJournal, Journal)


def test_a_round_trip_keeps_every_field(tmp_path: Path) -> None:
    rig = Rig()
    full, bare = a_full_tick(), tick(at(9, 15, 2), B)
    journal = FileJournal(tmp_path, rig.clock)
    journal.append(full)
    journal.append(bare)
    journal.flush()
    back = list(FileJournal(tmp_path, rig.clock).replay(DAY))
    assert back == [full, bare]
    first = back[0]
    assert isinstance(first, TickEvent)
    assert str(first.price) == "123.4500"  # not only an equal number
    assert first.ts.utcoffset() == timedelta(hours=5, minutes=30)
    assert first.recv_ts.utcoffset() == timedelta(hours=5, minutes=30)


def test_a_line_has_every_field_of_a_tick_decimals_as_text_and_times_in_utc(
    tmp_path: Path,
) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    journal.append(a_full_tick())
    journal.flush()
    record = json.loads(lines(tmp_path / "2027-01-04" / "fake.jsonl")[0])
    assert set(record) == {f.name for f in dataclasses.fields(TickEvent)} | {"seq", "type"}
    assert record["price"] == "123.4500"
    assert record["source"] == "fake"
    assert record["ts"] == "2027-01-04T03:45:01.500000+00:00"


def test_one_file_per_day_and_source(tmp_path: Path) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    journal.append(tick(at(9, 15, 1), source="one"))
    journal.append(tick(at(9, 15, 2), source="two"))
    journal.append(tick(at(9, 15, 3, day=date(2027, 1, 5)), source="one"))
    journal.flush()
    assert files(tmp_path) == [
        "2027-01-04/one.jsonl",
        "2027-01-04/two.jsonl",
        "2027-01-05/one.jsonl",
    ]


def test_several_sources_replay_in_arrival_order(tmp_path: Path) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    sent = [tick(at(9, 15, 9 - n), source=("one", "two")[n % 2]) for n in range(6)]
    for one in sent:
        journal.append(one)
    journal.flush()
    assert list(journal.replay(DAY)) == sent


def test_one_sources_files_can_be_deleted_and_the_rest_still_replay(tmp_path: Path) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    sent = [tick(at(9, 15, n), source=("one", "two")[n % 2]) for n in range(6)]
    for one in sent:
        journal.append(one)
    journal.flush()
    (tmp_path / "2027-01-04" / "one.jsonl").unlink()
    assert list(journal.replay(DAY)) == sent[1::2]


@pytest.mark.parametrize("source", ["", "..", "a/b", "a\\b", "_gaps", "Upper"])
def test_a_source_that_cannot_name_a_file_is_refused(tmp_path: Path, source: str) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    with pytest.raises(JournalError):
        journal.append(tick(at(9, 15, 1), source=source))
    journal.flush()
    assert files(tmp_path) == []


def test_only_ticks_are_journaled(tmp_path: Path) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    with pytest.raises(TypeError):
        journal.append(
            SystemAlert(ts=at(9, 15), severity=Severity.INFO, message="x", module="y")
        )


def test_append_only_buffers_and_writes_after_100_ms(tmp_path: Path) -> None:
    rig = Rig()
    journal = FileJournal(tmp_path, rig.clock)
    rig.run_to(at(9, 15))
    journal.append(tick(at(9, 15)))
    journal.append(tick(at(9, 15)))
    rig.run_to(at(9, 15) + 99 * MS)
    assert files(tmp_path) == []
    rig.run_to(at(9, 15) + 100 * MS)
    assert len(lines(tmp_path / "2027-01-04" / "fake.jsonl")) == 2
    journal.append(tick(at(9, 15, 1)))  # a new batch gets its own timer
    rig.run_to(at(9, 15, 1))
    assert len(lines(tmp_path / "2027-01-04" / "fake.jsonl")) == 3


def test_a_full_batch_is_written_at_once(tmp_path: Path) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    for _ in range(999):
        journal.append(tick(at(9, 15)))
    assert files(tmp_path) == []
    journal.append(tick(at(9, 15)))
    assert len(lines(tmp_path / "2027-01-04" / "fake.jsonl")) == 1000


def test_a_half_written_last_line_is_skipped_counted_and_cut_before_writing(
    tmp_path: Path,
) -> None:
    clock = Rig().clock
    first = FileJournal(tmp_path, clock)
    first.append(tick(at(9, 15, 1)))
    first.flush()
    path = tmp_path / "2027-01-04" / "fake.jsonl"
    with path.open("ab") as handle:
        handle.write(b'{"seq": 2, "type": "ti')
    again = FileJournal(tmp_path, clock)
    assert list(again.replay(DAY)) == [tick(at(9, 15, 1))]
    assert again.skipped_lines == 1
    again.append(tick(at(9, 15, 2)))
    again.flush()
    assert list(again.replay(DAY)) == [tick(at(9, 15, 1)), tick(at(9, 15, 2))]
    assert [json.loads(line)["seq"] for line in lines(path)] == [1, 2]


@pytest.mark.parametrize(
    "bad",
    [
        b"not json",
        b"{}",
        b"[1]",
        b"\xff\xfe",
        b"",
    ],
)
@pytest.mark.parametrize("position", [1, 2], ids=["middle", "complete last line"])
def test_a_bad_line_anywhere_else_is_refused(tmp_path: Path, bad: bytes, position: int) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    journal.append(tick(at(9, 15, 1)))
    journal.append(tick(at(9, 15, 2)))
    journal.flush()
    path = tmp_path / "2027-01-04" / "fake.jsonl"
    kept = path.read_bytes().split(b"\n")[:-1]
    kept.insert(position, bad)
    path.write_bytes(b"".join(line + b"\n" for line in kept))
    with pytest.raises(JournalError, match=rf"fake\.jsonl line {position + 1}"):
        list(journal.replay(DAY))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("price", "a lot"),
        ("price", 100),
        ("volume_delta", "1"),
        ("ts", "2027-01-04T03:45:01"),
        ("source", "other"),
        ("type", "bar"),
        ("seq", None),
    ],
)
def test_a_record_with_a_wrong_value_is_refused_without_quoting_it(
    tmp_path: Path, key: str, value: object
) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    journal.append(tick(at(9, 15, 1)))
    journal.flush()
    path = tmp_path / "2027-01-04" / "fake.jsonl"
    record = json.loads(lines(path)[0])
    record[key] = value
    path.write_bytes(json.dumps(record).encode() + b"\n")
    with pytest.raises(JournalError) as raised:
        list(journal.replay(DAY))
    assert "a lot" not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


def test_gaps_are_kept_with_the_day(tmp_path: Path) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    journal.record_gap(at(9, 16), at(9, 18))
    journal.record_gap(at(10, 0), at(10, 1))
    assert FileJournal(tmp_path, Rig().clock).gaps(DAY) == [
        (at(9, 16), at(9, 18)),
        (at(10, 0), at(10, 1)),
    ]
    assert list(journal.replay(DAY)) == []


def test_a_half_written_gap_line_is_skipped_and_cut_before_the_next(tmp_path: Path) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    journal.record_gap(at(9, 16), at(9, 18))
    with (tmp_path / "2027-01-04" / "_gaps.jsonl").open("ab") as handle:
        handle.write(b'{"from": "2027')
    assert journal.gaps(DAY) == [(at(9, 16), at(9, 18))]
    journal.record_gap(at(10, 0), at(10, 1))
    assert journal.gaps(DAY) == [(at(9, 16), at(9, 18)), (at(10, 0), at(10, 1))]


# --- A failing write --------------------------------------------------------------------


def broken_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    write = journal_module._write

    def fail(path: Path, data: bytes) -> None:
        if path.name == "_gaps.jsonl":
            write(path, data)
        else:
            raise OSError("made up: SECRETDETAIL")

    monkeypatch.setattr(journal_module, "_write", fail)


def test_a_failing_write_publishes_a_critical_alert_and_faults_the_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken_disk(monkeypatch)
    rig = JournalRig(tmp_path)
    alerts: list[SystemAlert] = []
    rig.bus.subscribe(SystemAlert, alerts.append, critical=True)
    rig.send(tick(at(9, 15, 1)))
    rig.run_to(at(9, 15, 2))
    rig.bus.dispatch_pending()
    assert rig.bus.faulted
    assert [a.severity for a in alerts] == [Severity.CRITICAL]
    assert "SECRETDETAIL" not in alerts[0].message

    # The journal stays failed: no second alert, nothing more written, nothing kept.
    for second in range(3, 8):
        rig.send(tick(at(9, 15, second)))
    rig.journal.flush()
    rig.bus.dispatch_pending()
    assert len(alerts) == 1
    assert rig.journal.failed
    assert rig.journal.lost_records == 6


# --- Slow flushes -----------------------------------------------------------------------


def a_timer(*durations_ms: float) -> Any:
    """A stand-in for time.perf_counter: each flush takes the next duration."""
    readings: list[float] = []
    for took in durations_ms:
        readings += [0.0, took / 1000]
    return iter(readings).__next__


def test_the_slow_flush_warning_is_logged_at_most_once_a_minute(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = Rig()
    journal = FileJournal(tmp_path, rig.clock, timer=a_timer(60, 70, 80, 90))
    start = rig.clock.now()
    with caplog.at_level(logging.WARNING):
        for second in (0, 30, 59, 60):
            rig.clock.advance_to(start + timedelta(seconds=second))
            journal.append(tick(at(9, 15, second)))
            journal.flush()
    said = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert said == ["a journal flush took 60 ms", "a journal flush took 90 ms"]
    assert journal.slow_flushes == 4  # the count stays exact


def test_a_slow_flush_is_counted_and_logged_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    journal = FileJournal(tmp_path, Rig().clock, timer=a_timer(10, 50, 80))
    with caplog.at_level(logging.WARNING):
        for second, many in enumerate((1, 1, 500), 1):  # one line a flush, not a tick
            for _ in range(many):
                journal.append(tick(at(9, 15, second)))
            journal.flush()
    said = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert said == ["a journal flush took 80 ms"]
    assert journal.slow_flushes == 1
    assert journal.slowest_flush_ms == 80


def test_a_flush_with_nothing_to_write_is_not_timed(tmp_path: Path) -> None:
    journal = FileJournal(tmp_path, Rig().clock, timer=a_timer())
    journal.flush()
    assert (journal.slow_flushes, journal.slowest_flush_ms) == (0, 0)


# --- A killed process -------------------------------------------------------------------

# Writes 25 ticks in batches of ten. It stops in the middle of writing the third batch.
WRITER = """
import time
from tests.test_hub import A, Rig, at, tick
from trading.hub import journal as journal_module

write, calls = journal_module._write, []


def half(path, data):
    calls.append(1)
    if len(calls) < 3:
        return write(path, data)
    write(path, data[: data.index(b"\\n", len(data) // 2) + 20])
    print("writing", flush=True)
    time.sleep(60)  # to be killed here; the limit is for a test run that dies first


journal_module._write = half
journal = journal_module.FileJournal(__import__("pathlib").Path(__import__("sys").argv[1]),
                                     Rig().clock)
for n in range(25):
    journal.append(tick(at(9, 15, n * 4), price=str(100 + n)))
    if len(journal._pending) == 10 or n == 24:
        journal.flush()
"""


def test_a_process_killed_in_the_middle_of_a_write_is_restored(tmp_path: Path) -> None:
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(("src", "."))}
    writer = subprocess.Popen(
        [sys.executable, "-c", WRITER, str(tmp_path)],
        cwd=REPOSITORY,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert writer.stdout is not None
        said = writer.stdout.readline().strip()
    finally:
        writer.kill()
        # Returns once every holder of the pipes is gone, so the file is no longer written to.
        _, errors = writer.communicate(timeout=30)
    assert said == "writing", errors

    path = tmp_path / "2027-01-04" / "fake.jsonl"
    assert not path.read_bytes().endswith(b"\n")  # it was killed inside a line
    whole_lines = path.read_bytes().count(b"\n")
    assert 20 < whole_lines < 25

    rig = JournalRig(tmp_path, at(9, 17))
    rig.restore()
    recent = rig.hub.recent(A, 100)
    assert [t.price for t in recent] == [Decimal(100 + n) for n in range(whole_lines)]
    assert rig.journal.skipped_lines >= 1
    # Bars before the gap are there; the one forming at the kill is not.
    last = recent[-1].recv_ts
    assert rig.journal.gaps(DAY) == [(last - MARGIN, at(9, 17))]
    assert [b.end_ts for b in rig.hub.bars(A, M1, 10)] == [at(9, 16)]

    run(rig, [tick(at(9, 17, 5), price="200")])
    rig.journal.flush()
    numbers = [json.loads(line)["seq"] for line in lines(path)]
    assert numbers == list(range(1, whole_lines + 2))  # the half line is gone


# --- Restart ----------------------------------------------------------------------------


def a_morning() -> list[TickEvent]:
    """Two instruments, quiet minutes, boundaries, and a tick that arrives after its timer."""
    times = [
        (at(9, 15, 1), A),
        (at(9, 15, 30), B),
        (at(9, 15, 59.9), A),
        (at(9, 16, 0), A),
        (at(9, 16, 30), B),
        (at(9, 18, 45), A),
        (at(9, 19, 59), A),
        (at(9, 20, 0), B),
        (at(9, 20, 10), A),
        (at(9, 22, 5), A),
    ]
    sent = [tick(ts, i, price=str(100 + n)) for n, (ts, i) in enumerate(times)]
    # Its bar (09:16) was closed by the timer before it arrived: it stays out of the bars.
    late = dataclasses.replace(tick(at(9, 16, 59), B, price="999"), recv_ts=at(9, 18, 50))
    sent.insert(6, late)
    return sent


def outside(bars: list[BarEvent], down: datetime, back: datetime) -> list[BarEvent]:
    """The bars that do not overlap the time from `down` to `back`."""
    return [bar for bar in bars if not (bar.start_ts < back and bar.end_ts > down)]


def run(rig: Rig, ticks: list[TickEvent]) -> None:
    for one in ticks:
        rig.run_to(max(one.recv_ts, rig.clock.now()))
        rig.bus.publish(one)
        rig.bus.dispatch_pending()


@pytest.mark.parametrize("stop", range(len(a_morning()) + 1))
def test_a_restart_after_any_tick_loses_only_the_bars_around_it(
    tmp_path: Path, stop: int
) -> None:
    ticks = a_morning()
    whole = JournalRig(tmp_path / "whole")
    run(whole, ticks)
    whole.run_to(at(9, 31))

    first = JournalRig(tmp_path / "split")
    run(first, ticks[:stop])
    first.journal.flush()
    stopped_at = first.clock.now()
    then = state(first)
    written = files(tmp_path / "split")
    size = sum((tmp_path / "split" / name).stat().st_size for name in written)

    second = JournalRig(tmp_path / "split", stopped_at)  # back at once
    second.restore()
    heard = max((t.recv_ts for t in ticks[:stop]), default=at(0, 0))
    down = heard - MARGIN if stop else heard

    def without_the_gap(whole_state: dict[str, Any]) -> dict[str, Any]:
        bars = [outside(kept, down, stopped_at) for kept in whole_state["bars"]]
        return {**whole_state, "bars": bars}

    assert state(second) == without_the_gap(then)
    assert second.published == []  # replayed bars are not published again
    # Nothing is journaled twice.
    assert sum((tmp_path / "split" / name).stat().st_size for name in written) == size

    run(second, ticks[stop:])
    second.run_to(at(9, 31))
    assert state(second) == without_the_gap(state(whole))  # the forming bars were rebuilt
    assert second.hub.late_ticks == whole.hub.late_ticks
    assert list(second.journal.replay(DAY)) == ticks


def test_the_morning_has_a_late_tick_the_timer_shut_out(tmp_path: Path) -> None:
    rig = JournalRig(tmp_path)
    run(rig, a_morning())
    assert rig.hub.late_ticks == 1


def test_a_bar_that_overlaps_a_time_the_process_was_down_is_dropped(tmp_path: Path) -> None:
    first = JournalRig(tmp_path)
    run(first, [tick(at(9, 15, 1)), tick(at(9, 16, 1)), tick(at(9, 17, 30))])
    first.journal.flush()

    second = JournalRig(tmp_path, at(9, 21, 30))  # down from 09:17:30 to 09:21:30
    second.restore()
    run(second, [tick(at(9, 21, 40)), tick(at(9, 22, 10))])
    second.run_to(at(9, 31))
    ends = [bar.end_ts for bar in second.hub.bars(A, M1, 10)]
    # 09:18 (forming at the stop) and 09:22 (forming at the return) are not whole.
    assert ends == [at(9, 16), at(9, 17), at(9, 23)]
    # The 5m bars 09:15-09:20 and 09:20-09:25 both overlap the outage.
    assert list(second.hub.bars(A, M5, 10)) == []
    assert [b.end_ts for b in second.published if isinstance(b, BarEvent)] == [at(9, 23)]
    assert second.journal.gaps(DAY) == [(at(9, 17, 30) - MARGIN, at(9, 21, 30))]


@pytest.mark.parametrize(
    ("last", "ends"),
    [
        (at(9, 16, 0.5), []),  # the 09:16 bar ended inside the margin: a tick may be missing
        (at(9, 16, 1.5), [at(9, 16)]),
    ],
)
def test_the_outage_starts_before_the_last_tick_that_was_kept(
    tmp_path: Path, last: datetime, ends: list[datetime]
) -> None:
    first = JournalRig(tmp_path)
    run(first, [tick(at(9, 15, 1)), tick(last)])
    first.journal.flush()
    assert [bar.end_ts for bar in first.hub.bars(A, M1, 10)] == [at(9, 16)]

    second = JournalRig(tmp_path, last)
    second.restore()
    assert [bar.end_ts for bar in second.hub.bars(A, M1, 10)] == ends


def test_a_second_restart_still_knows_about_the_first_outage(tmp_path: Path) -> None:
    first = JournalRig(tmp_path)
    run(first, [tick(at(9, 15, 1)), tick(at(9, 16, 30))])
    first.journal.flush()
    second = JournalRig(tmp_path, at(9, 18, 30))
    second.restore()
    run(second, [tick(at(9, 18, 40)), tick(at(9, 20, 10)), tick(at(9, 21, 10))])
    second.journal.flush()
    then = state(second)

    third = JournalRig(tmp_path, second.clock.now())
    third.restore()
    assert state(third) == then
    assert [bar.end_ts for bar in third.hub.bars(A, M1, 10)] == [at(9, 16), at(9, 21)]
    assert list(third.hub.bars(A, M5, 10)) == []


def test_a_restart_with_no_journal_drops_the_bar_it_came_back_in(tmp_path: Path) -> None:
    rig = JournalRig(tmp_path, at(10, 0, 30))
    rig.restore()
    run(rig, [tick(at(10, 0, 40)), tick(at(10, 1, 10))])
    rig.run_to(at(10, 3))
    assert [bar.end_ts for bar in rig.hub.bars(A, M1, 10)] == [at(10, 2)]


def test_the_hub_restores_only_before_its_first_tick(tmp_path: Path) -> None:
    rig = JournalRig(tmp_path)
    run(rig, [tick(at(9, 15, 1))])
    with pytest.raises(RuntimeError):
        rig.restore()


# --- Through the composition root -------------------------------------------------------


def engine(
    folder: Path, ticks: list[TickEvent], resume_at: datetime | None = None
) -> tuple[Engine, FakeNotifier]:
    config = RunConfig.model_validate(
        {"mode": "backtest", "feed": {"name": "replay"}, "broker": {"name": "simulated"}}
    )
    notifier = FakeNotifier()
    built = build_engine(
        config, notifier=notifier, ticks=ticks, journal_dir=folder, resume_at=resume_at
    )
    return built, notifier


@pytest.mark.parametrize("stop", [1, 59, 60, 61, 121])
def test_the_engine_restarts_from_its_journal(tmp_path: Path, stop: int) -> None:
    ticks = fake_ticks(200)
    whole, _ = engine(tmp_path / "whole", ticks)
    whole.start()
    first, _ = engine(tmp_path / "split", ticks[:stop])
    first.start()  # it flushes what is buffered when it ends
    second, _ = engine(tmp_path / "split", ticks[stop:], resume_at=ticks[stop - 1].ts)
    second.start()
    assert second.status is RunStatus.FINISHED
    down, back = ticks[stop - 1].recv_ts - MARGIN, ticks[stop - 1].ts
    kept = outside(list(whole.hub.bars(FAKE_INSTRUMENT, M1, 10)), down, back)
    assert list(second.hub.bars(FAKE_INSTRUMENT, M1, 10)) == kept
    assert second.hub.recent(FAKE_INSTRUMENT, 500) == whole.hub.recent(FAKE_INSTRUMENT, 500)
    assert second.strategy.ticks_seen == 200 - stop  # replay goes to the hub only
    assert second.tick_journal is not None
    assert list(second.tick_journal.replay(DAY)) == ticks


def test_the_engine_does_not_start_on_a_damaged_journal(tmp_path: Path) -> None:
    (tmp_path / "2027-01-04").mkdir()
    (tmp_path / "2027-01-04" / "fake.jsonl").write_bytes(b"rubbish\n")
    built, _ = engine(tmp_path, fake_ticks(5))
    with pytest.raises(JournalError):
        built.start()
    assert built.status is RunStatus.FAILED
    assert built.strategy.ticks_seen == 0


def test_the_engine_fails_and_tells_the_owner_if_the_journal_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken_disk(monkeypatch)
    for count in (3, 1):  # by the timer during the run, and by the last flush
        built, notifier = engine(tmp_path / str(count), fake_ticks(count))
        built.start()
        assert built.status is RunStatus.FAILED
        assert len(notifier.messages) == 1


# --- The clean-stop marker ------------------------------------------------------------------


def test_the_clean_stop_marker_is_written_after_the_buffered_ticks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write, order = journal_module._write, []

    def noted(path: Path, data: bytes) -> None:
        order.append(path.name)
        write(path, data)

    monkeypatch.setattr(journal_module, "_write", noted)
    rig = Rig()
    journal = FileJournal(tmp_path, rig.clock)
    assert journal.clean_stop(DAY) is None
    journal.append(tick(at(9, 15, 1)))
    journal.mark_clean_stop()

    assert order == ["fake.jsonl", "_stop.jsonl"]
    assert journal.clean_stop(DAY) == rig.clock.now()
    assert list(journal.replay(DAY)) == [tick(at(9, 15, 1))]  # the marker is not a tick file
    rig.clock.advance_to(rig.clock.now() + timedelta(minutes=5))
    again = FileJournal(tmp_path, rig.clock)
    again.mark_clean_stop()
    assert again.clean_stop(DAY) == rig.clock.now()  # the latest one


def test_a_half_written_marker_is_ignored_and_a_damaged_one_refused(tmp_path: Path) -> None:
    journal = FileJournal(tmp_path, Rig().clock)
    journal.mark_clean_stop()
    path = next(tmp_path.rglob("_stop.jsonl"))
    whole = path.read_bytes()
    path.write_bytes(whole + b'{"ts": "20')
    assert journal.clean_stop(DAY) == Rig().clock.now()
    journal.mark_clean_stop()  # the half line is cut off first
    assert journal.clean_stop(DAY) == Rig().clock.now()
    path.write_bytes(b"rubbish\n")
    with pytest.raises(JournalError, match="_stop.jsonl line 1"):
        journal.clean_stop(DAY)


def test_the_engine_marks_a_run_that_finished(tmp_path: Path) -> None:
    ticks = fake_ticks(5)
    built, _ = engine(tmp_path, ticks)
    built.start()
    assert built.tick_journal is not None
    assert built.tick_journal.clean_stop(DAY) == built.clock.now()


def test_the_engine_marks_a_run_that_was_stopped(tmp_path: Path) -> None:
    built, _ = engine(tmp_path, fake_ticks(5))
    built.bus.subscribe(TickEvent, lambda _tick: built.stop(), critical=False)
    built.start()
    assert built.status is RunStatus.STOPPED
    assert built.tick_journal is not None
    assert built.tick_journal.clean_stop(DAY) is not None


def test_the_engine_does_not_mark_a_killed_or_failed_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    killed, _ = engine(tmp_path / "killed", fake_ticks(5))
    killed.bus.subscribe(TickEvent, lambda _tick: killed.kill(), critical=False)
    killed.start()
    assert killed.status is RunStatus.KILLED
    assert not list((tmp_path / "killed").rglob("_stop.jsonl"))

    broken_disk(monkeypatch)
    failed, _ = engine(tmp_path / "failed", fake_ticks(3))
    failed.start()
    assert failed.status is RunStatus.FAILED
    assert not list((tmp_path / "failed").rglob("_stop.jsonl"))


def test_a_marker_that_cannot_be_written_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = journal_module._write

    def refuse_marker(path: Path, data: bytes) -> None:
        if path.name == "_stop.jsonl":
            raise OSError("disk full")
        write(path, data)

    monkeypatch.setattr(journal_module, "_write", refuse_marker)
    built, notifier = engine(tmp_path, fake_ticks(3))
    built.start()
    assert built.status is RunStatus.FAILED
    assert len(notifier.messages) == 1
