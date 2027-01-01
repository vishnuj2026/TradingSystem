"""End-of-day compaction (task card P2-4). Every tick, instrument and holiday here is made up."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from tests.test_parquet import CALL, DAY, INSTRUMENTS, M1, SPOT, at, files, ids, record
from trading.core.calendar import FileCalendar, load_calendar
from trading.core.events import BarEvent, TickEvent
from trading.core.models import InstrumentRecord
from trading.core.types import BarDataset, BrokerName
from trading.hub.journal import FileJournal
from trading.storage.parquet import ParquetMarketDataStore
from trading.storage.sqlite import SqliteInstrumentStore
from trading.tools import compact_eod
from trading.tools.compact_eod import CompactError, Report, compact

from tests.test_hub import Rig  # isort: skip

SESSIONS = """
kind: sessions
version: "1"
exchange: NSE
covers: {from: 2031-01-01, to: 2031-12-31}
weekend: [saturday, sunday]
regular: {open: "09:15", close: "15:30"}
holidays: []
"""
ONE = BrokerName("alpha")


def tick(
    instrument: InstrumentRecord,
    ts: datetime,
    price: str = "100",
    *,
    recv: datetime | None = None,
    source: str = "alpha",
) -> TickEvent:
    return TickEvent(
        ts=ts,
        instrument_id=instrument.instrument_id,
        price=Decimal(price),
        volume_delta=2,
        recv_ts=recv or ts + timedelta(milliseconds=200),
        source=BrokerName(source),
    )


@pytest.fixture
def calendar(tmp_path: Path) -> FileCalendar:
    folder = tmp_path / "calendars"
    folder.mkdir()
    (folder / "sessions-NSE.yaml").write_text(SESSIONS, encoding="utf-8")
    return load_calendar(folder)


class Day:
    def __init__(self, root: Path, calendar: FileCalendar) -> None:
        self.journal_folder = root / "journal"
        self.market = root / "market"
        self.calendar = calendar
        self.store = ParquetMarketDataStore(self.market)
        rig = Rig()
        self.journal = FileJournal(self.journal_folder, rig.clock)

    def write(self, ticks: Sequence[TickEvent]) -> None:
        for item in ticks:
            self.journal.append(item)
        self.journal.flush()

    def compact(self, instruments: dict[str, InstrumentRecord] | None = None) -> Report:
        return compact(
            self.journal, DAY, instruments or dict(INSTRUMENTS), self.calendar, self.store,
            grace=timedelta(seconds=1),
        )

    def bars(self) -> list[BarEvent]:
        return [s.bar for s in self.store.read_bars(BarDataset.BUILT, DAY, ids(), M1)]


@pytest.fixture
def day(tmp_path: Path, calendar: FileCalendar) -> Day:
    return Day(tmp_path, calendar)


def a_morning() -> list[TickEvent]:
    """Two instruments, a late tick, one before the open, and one well after the last bar."""
    return [
        tick(SPOT, at(-5), "90"),  # before the open: journaled, in no bar
        tick(SPOT, at(0, 1), "100"),
        tick(CALL, at(0, 2), "10", source="beta"),
        tick(SPOT, at(0, 30), "103"),
        tick(CALL, at(0, 40), "11"),
        tick(SPOT, at(0, 59), "99"),
        tick(SPOT, at(1, 5), "101"),
        tick(CALL, at(0, 59), "50", recv=at(1, 6)),  # after its bar closed: late
        tick(SPOT, at(2, 30), "102"),
        tick(CALL, at(5, 0), "12"),
    ]


def test_bars_are_built_as_the_live_hub_builds_them(day: Day) -> None:
    day.write(a_morning())

    report = day.compact()

    live = Rig(at(-10))  # its hub already listens to the bus
    for item in a_morning():
        live.clock.advance_to(item.recv_ts)
        live.bus.publish(item)
        live.bus.dispatch_pending()
    by_time = sorted(live.published, key=lambda b: (b.end_ts, b.instrument_id))
    assert day.bars() == by_time
    assert [(b.instrument_id, b.start_ts, b.close) for b in by_time] == [
        ("CALL", at(0), Decimal("11")),
        ("SPOT", at(0), Decimal("99")),
        ("SPOT", at(1), Decimal("101")),
        ("SPOT", at(2), Decimal("102")),
    ]
    assert (report.ticks, report.bars, report.late_ticks, report.out_of_session_ticks) == (
        10, 4, 1, 1,
    )


def test_every_journaled_tick_is_stored_and_the_sources_of_a_bar_are_kept(day: Day) -> None:
    day.write(a_morning())

    day.compact()

    stored = list(day.store.read_ticks(DAY, ids()))
    assert stored == a_morning()
    (call, spot, *_) = day.store.read_bars(BarDataset.BUILT, DAY, ids(), M1)
    assert (call.sources, spot.sources) == (frozenset({"alpha", "beta"}), frozenset({"alpha"}))


def test_compacting_the_same_journal_twice_gives_the_same_data(day: Day) -> None:
    day.write(a_morning())

    first = day.compact()
    data = (day.bars(), list(day.store.read_ticks(DAY, ids())))
    count = len(files(day.market))
    second = day.compact()

    assert second == first
    assert (day.bars(), list(day.store.read_ticks(DAY, ids()))) == data
    assert len(files(day.market)) == count
    assert (day.journal_folder / DAY.isoformat() / "alpha.jsonl").exists()  # never deleted


def test_a_bar_that_overlaps_a_time_the_process_was_down_is_dropped(day: Day) -> None:
    day.write(a_morning())
    day.journal.record_gap(at(1, 30), at(1, 45))

    report = day.compact()

    assert [b.start_ts for b in day.bars() if b.instrument_id == "SPOT"] == [at(0), at(2)]
    assert report.bars_in_gaps == 1


def test_a_bar_the_journal_does_not_show_to_be_complete_is_dropped(day: Day) -> None:
    """The process may have died: nothing tells that the last minute was heard to its end."""
    day.write([tick(SPOT, at(0, 1)), tick(SPOT, at(1, 5)), tick(SPOT, at(2, 0.5))])

    report = day.compact()

    # The last tick arrived at 2:00.7. Minute 1 ended at 2:00, less than the batch wait and the
    # grace before that.
    assert [b.start_ts for b in day.bars()] == [at(0)]
    assert report.bars_unfinished == 2


def test_a_tick_that_arrived_on_a_later_day_does_not_show_the_day_was_heard(day: Day) -> None:
    """The journal files a tick under its exchange date, whenever it arrived."""
    late_arrival = at(0, 30) + timedelta(days=1)
    day.write([
        tick(SPOT, at(0, 1)),
        tick(SPOT, at(1, 5)),
        tick(SPOT, at(2, 0.5)),
        tick(SPOT, at(0, 30), recv=late_arrival),
    ])

    report = day.compact()

    assert [b.start_ts for b in day.bars()] == [at(0)]
    assert report.bars_unfinished == 2


def test_a_tick_with_no_usable_price_is_left_out_and_counted(day: Day) -> None:
    day.write([tick(SPOT, at(0, 1)), tick(SPOT, at(0, 2), "NaN"), tick(SPOT, at(3))])

    report = day.compact()

    assert (report.ticks, report.unstorable_ticks, report.bad_price_ticks) == (2, 1, 1)
    assert len(list(day.store.read_ticks(DAY, ids()))) == 2


def test_an_unknown_instrument_or_exchange_refuses_the_day(day: Day) -> None:
    stranger = record("STRANGER")
    day.write([tick(SPOT, at(0, 1)), tick(stranger, at(0, 2))])

    with pytest.raises(CompactError, match="1 journaled instrument"):
        day.compact()
    foreign = record("STRANGER", exchange="XYZ")
    with pytest.raises(CompactError, match="XYZ"):
        day.compact({**INSTRUMENTS, foreign.instrument_id: foreign})
    assert not day.market.exists()


def test_an_empty_day_is_refused(day: Day) -> None:
    with pytest.raises(CompactError, match="no ticks"):
        day.compact()
    assert not day.market.exists()


def test_a_difference_in_row_counts_is_an_error(
    day: Day, monkeypatch: pytest.MonkeyPatch
) -> None:
    day.write(a_morning())
    monkeypatch.setattr(ParquetMarketDataStore, "read_ticks", lambda *_: iter(()))

    with pytest.raises(CompactError, match="row counts differ"):
        day.compact()


def test_the_command_reads_the_reference_database_and_prints_counts(
    tmp_path: Path, calendar: FileCalendar, day: Day, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(compact_eod, "REPOSITORY", tmp_path)
    listed = [replace(SPOT, valid_from=DAY), replace(CALL, valid_from=DAY)]
    SqliteInstrumentStore(tmp_path / "data" / "reference" / "instruments.sqlite").save(
        listed, at(-30)
    )
    config = tmp_path / "run.yaml"
    config.write_text(
        "mode: backtest\nfeed: {name: replay}\ncalendar_dir: calendars\n"
        "storage: {market_data: made_here}\n",
        encoding="utf-8",
    )
    day.write(a_morning())
    argv = ["--journal", str(day.journal_folder), "--day", DAY.isoformat(), "--config", str(config)]

    assert compact_eod.main(argv) == 0

    out = capsys.readouterr().out
    assert "ticks: 10" in out and "1m bars: 4" in out
    assert (tmp_path / "made_here" / "bars" / "built").is_dir()
    assert compact_eod.main([*argv[:3], date(2031, 1, 7).isoformat(), *argv[4:]]) == 1
    assert "no ticks" in capsys.readouterr().out
