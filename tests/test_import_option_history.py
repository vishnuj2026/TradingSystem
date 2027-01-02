"""The option history importer (card P5-7). Every zip, row, price and date here is made up."""

from __future__ import annotations

import hashlib
import json
import logging
import zipfile
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from trading.core.clock import EXCHANGE_TZ
from trading.core.models import StoredBar
from trading.core.types import BarDataset, BrokerName, InstrumentId, Timeframe
from trading.storage.parquet import ParquetMarketDataStore
from trading.tools import import_option_history as tool

# Thursdays are expiries. 16 January is a holiday, so that week expires on the 15th. 6 February
# has a special evening session on the 7th only as an ordinary day here.
CALENDAR = {
    "sessions-NSE.yaml": """
kind: sessions
version: "1"
exchange: NSE
covers: {from: 2031-01-01, to: 2031-12-31}
weekend: [saturday, sunday]
regular: {open: "09:15", close: "15:30"}
holidays: [2031-01-16]
""",
    "expiry-NIFTY.yaml": """
kind: expiry_rules
version: "1"
underlying: NIFTY
exchange: NSE
rules:
  - {effective_from: 2031-01-01, weekly: thursday, monthly: thursday}
""",
}
HEADER = "Date,Timestamp,Open,High,Low,Close,Volume,OI,Ticker"
EXPIRY = date(2031, 1, 9)
DAY1, DAY2 = date(2031, 1, 8), date(2031, 1, 9)
CE = InstrumentId("NFO:NIFTY:OPT:2031-01-09:20000:CE")
PE = InstrumentId("NFO:NIFTY:OPT:2031-01-09:20000:PE")
# Values that appear nowhere else, so that a leak into the output would show.
PRICES = ("111.15", "222.25", "105.05", "133.35")


def row(
    day: date,
    clock: str = "09:15:00",
    prices: Sequence[str] = PRICES,
    volume: str = "150",
    oi: str = "7500",
) -> str:
    stamp = f"{day:%d-%m-%Y} {clock}"
    return ",".join([day.isoformat(), stamp, *prices, volume, oi, "made up"])


def member(strike: int, side: str, named: date = EXPIRY) -> str:
    return f"{strike}{side}_{named:%Y%m%d}.csv"


def make_zip(
    root: Path, members: Mapping[str, Sequence[str]], named: date = EXPIRY, header: str = HEADER
) -> Path:
    folder = root / "data" / "optionhistory" / "2031" / "01"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{named:%Y%m%d}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, rows in members.items():
            archive.writestr(name, "\n".join([header, *rows]) + "\n")
    return path


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "config" / "calendars"
    folder.mkdir(parents=True)
    for name, text in CALENDAR.items():
        (folder / name).write_text(text, encoding="utf-8")
    return tmp_path


def run(root: Path, path: Path, *extra: str, lot: str = "65") -> tuple[int, str]:
    said: list[str] = []
    ticks = iter((100.0, 103.5))
    code = tool.run(
        [str(path), "--lot-size", lot, *extra],
        root=root,
        show=said.append,
        timer=lambda: next(ticks),
    )
    return code, "\n".join(said)


def store(root: Path) -> ParquetMarketDataStore:
    return ParquetMarketDataStore(root / "data" / "market")


def stored(root: Path, day: date, *ids: InstrumentId) -> list[StoredBar]:
    return list(
        store(root).read_bars(BarDataset.OPTION_HISTORY, day, ids or (CE, PE), Timeframe("1m"))
    )


def record(root: Path) -> dict[str, object]:
    path = root / "data" / "market" / "bars" / "option_history" / "import.json"
    loaded: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def snapshot(folder: Path) -> dict[str, tuple[int, str]]:
    return {
        p.relative_to(folder).as_posix(): (
            p.stat().st_mtime_ns,
            hashlib.sha256(p.read_bytes()).hexdigest(),
        )
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def simple(root: Path) -> Path:
    return make_zip(
        root,
        {
            member(20000, "CE"): [row(DAY1), row(DAY1, "09:16:00"), row(DAY2)],
            member(20000, "PE"): [row(DAY1)],
        },
    )


def test_the_rows_are_stored_as_one_minute_bars(root: Path) -> None:
    code, said = run(root, simple(root))
    assert code == 0, said
    first, other, second = stored(root, DAY1)
    assert (first.bar.instrument_id, other.bar.instrument_id) == (CE, PE)
    assert first.bar.start_ts == datetime(2031, 1, 8, 9, 15, tzinfo=EXCHANGE_TZ)
    assert first.bar.end_ts == datetime(2031, 1, 8, 9, 16, tzinfo=EXCHANGE_TZ)
    assert second.bar.start_ts == datetime(2031, 1, 8, 9, 16, tzinfo=EXCHANGE_TZ)
    assert (first.bar.open, first.bar.high, first.bar.low, first.bar.close) == tuple(
        map(Decimal, PRICES)
    )
    assert first.bar.volume == 150
    assert first.bar.open_interest is None  # decision 100: not read
    assert first.bar.source == BrokerName("optionhistory")
    assert first.sources == frozenset({BrokerName("optionhistory")})
    assert first.bar.is_backfill
    assert len(stored(root, DAY2)) == 1
    assert store(root).trade_dates(BarDataset.OPTION_HISTORY) == (DAY1, DAY2)
    assert store(root).trade_dates(BarDataset.BROKER_HISTORY) == ()
    assert "rows read: 4, written: 4, dropped: 0" in said
    assert "time: 3.5 s" in said
    assert "size on disk:" in said


DROPPED = {
    "bad_row": [
        "2031-01-08,not a time,1,1,1,1,1,1,x",
        row(DAY1, prices=("111.15", "NaN", "105.05", "133.35")),
        row(DAY1, volume="1.5"),
        "2031-01-08",
    ],
    "nonzero_seconds": [row(DAY1, "09:20:30")],
    "stamp_1530": [row(DAY1, "15:30:00")],
    "after_expiry": [row(date(2031, 1, 10)), row(DAY2, "15:31:00")],
    "not_positive": [
        row(DAY1, "09:21:00", ("0", "222.25", "0", "133.35")),
        row(DAY1, "09:22:00", ("-1", "222.25", "-1", "133.35")),
    ],
    "invalid_ohlc": [
        row(DAY1, "09:23:00", ("111.15", "105.05", "222.25", "133.35")),
        row(DAY1, "09:24:00", ("999.95", "222.25", "105.05", "133.35")),
    ],
    "negative_volume": [row(DAY1, "09:25:00", volume="-1")],
    "duplicate": [row(DAY1, prices=("106.05", "222.25", "105.05", "133.35"))],
}


@pytest.mark.parametrize("reason", DROPPED)
def test_each_row_rule_drops_its_rows_and_no_others(root: Path, reason: str) -> None:
    bad = DROPPED[reason]
    path = make_zip(root, {member(20000, "CE"): [row(DAY1), *bad, row(DAY1, "09:16:00")]})
    code, said = run(root, path)
    assert code == 0, said
    assert f"rows read: {len(bad) + 2}, written: 2, dropped: {len(bad)}" in said
    assert f"dropped, {reason}: {len(bad)}" in said
    assert said.count("dropped, ") == 1
    kept = stored(root, DAY1, CE)
    assert [b.bar.start_ts.minute for b in kept] == [15, 16]
    assert kept[0].bar.open == Decimal(PRICES[0])  # of two stamps the first is kept


def test_all_the_counts_add_up(root: Path) -> None:
    bad = [line for lines in DROPPED.values() for line in lines]
    path = make_zip(root, {member(20000, "CE"): [row(DAY1), *bad]})
    code, said = run(root, path)
    assert code == 0, said
    assert f"rows read: {len(bad) + 1}, written: 1, dropped: {len(bad)}" in said
    for reason, lines in DROPPED.items():
        assert f"dropped, {reason}: {len(lines)}" in said


def test_a_row_dropped_for_another_rule_is_not_the_first_of_its_stamp(root: Path) -> None:
    path = make_zip(root, {member(20000, "CE"): [row(DAY1, volume="-1"), row(DAY1)]})
    code, said = run(root, path)
    assert code == 0, said
    assert len(stored(root, DAY1, CE)) == 1
    assert "dropped, duplicate" not in said


def test_the_spot_and_futures_files_are_never_opened(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_zip(
        root,
        {
            member(20000, "CE"): [row(DAY1)],
            "nifty_spot.csv": [row(DAY1)],
            "nifty_future_20310109.csv": [row(DAY1)],
        },
    )
    opened: list[str] = []
    real = zipfile.ZipFile.open

    def spying(self: zipfile.ZipFile, name: str, *args: object, **kwargs: object) -> object:
        opened.append(str(name))
        return real(self, name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(zipfile.ZipFile, "open", spying)
    code, said = run(root, path)
    assert code == 0, said
    assert opened == [member(20000, "CE")]
    assert "files not opened: 2" in said


@pytest.mark.parametrize("left_out", ["20250925.zip", "20251224.zip"])
def test_a_left_out_zip_is_not_opened(root: Path, left_out: str) -> None:
    path = root / left_out  # not a zip at all: opening it would fail differently
    path.write_text("made up", encoding="utf-8")
    code, said = run(root, path)
    assert code == 1
    assert "left out" in said
    assert not (root / "data" / "market").exists()


def test_a_holiday_week_takes_the_day_before(root: Path) -> None:
    named = date(2031, 1, 16)  # a holiday: the calendar's expiry is the 15th
    day = date(2031, 1, 15)
    path = make_zip(root, {member(20000, "CE", named): [row(day)]}, named)
    code, said = run(root, path)
    assert code == 0, said
    held = InstrumentId("NFO:NIFTY:OPT:2031-01-15:20000:CE")
    assert len(stored(root, day, held)) == 1
    assert "expiry: 2031-01-15" in said


def test_rows_after_the_calendar_expiry_are_dropped_when_the_file_date_is_later(
    root: Path,
) -> None:
    named = date(2031, 1, 10)  # a Friday: the expiry is Thursday the 9th
    path = make_zip(root, {member(20000, "CE", named): [row(DAY2), row(named)]}, named)
    code, said = run(root, path)
    assert code == 0, said
    assert "expiry: 2031-01-09" in said
    assert "dropped, after_expiry: 1" in said


@pytest.mark.parametrize("named", [date(2031, 1, 7), date(2032, 1, 8)])
def test_a_date_the_calendar_cannot_explain_writes_nothing(root: Path, named: date) -> None:
    path = make_zip(root, {member(20000, "CE", named): [row(DAY1)]}, named)
    code, said = run(root, path)
    assert code == 1
    assert "calendar" in said
    assert not (root / "data" / "market").exists()


@pytest.mark.parametrize(
    "members, header, message",
    [
        ({"20000CE_20310109.csv": [row(DAY1)]}, "Date,Time,Open", "columns"),
        ({"20000CE_20310102.csv": [row(DAY1)]}, HEADER, "another date"),
        ({"nifty_spot.csv": [row(DAY1)]}, HEADER, "no option files"),
    ],
)
def test_a_zip_that_is_not_understood_writes_nothing(
    root: Path, members: Mapping[str, Sequence[str]], header: str, message: str
) -> None:
    path = make_zip(root, members, header=header)
    code, said = run(root, path)
    assert code == 1
    assert message in said
    assert not (root / "data" / "market").exists()


@pytest.mark.parametrize("name", ["week.zip", "20310109.csv"])
def test_a_file_not_named_as_an_expiry_is_refused(root: Path, name: str) -> None:
    (root / name).write_text("made up", encoding="utf-8")
    code, said = run(root, root / name)
    assert code == 1
    assert "YYYYMMDD.zip" in said


def test_two_imports_give_the_same_data_and_dataset_id(root: Path) -> None:
    path = simple(root)
    assert run(root, path)[0] == 0
    first = (stored(root, DAY1), stored(root, DAY2), record(root))
    code, said = run(root, path)
    assert code == 0, said
    assert (stored(root, DAY1), stored(root, DAY2), record(root)) == first
    assert "replaced: 4" in said


def test_the_record_names_what_made_the_data(root: Path) -> None:
    path = simple(root)
    assert run(root, path)[0] == 0
    held = record(root)
    assert held["row_rules"] == tool.ROW_RULES
    assert held["excluded"] == [
        "20250925.zip",
        "20251224.zip",
        "nifty_future_20260330.csv",
        "nifty_future_20260428.csv",
    ]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert held["zips"] == {
        path.name: {
            "size": path.stat().st_size,
            "sha256": digest,
            "expiry": "2031-01-09",
            "days": ["2031-01-08", "2031-01-09"],
            "lot_size": 65,
            "row_rules": tool.ROW_RULES,
            "complete": True,
        }
    }
    line = f"{path.name} {path.stat().st_size} {digest} 65 {tool.ROW_RULES}\n"
    assert held["dataset_id"] == hashlib.sha256(line.encode()).hexdigest()


def test_the_dataset_id_covers_every_imported_zip(root: Path) -> None:
    assert run(root, simple(root))[0] == 0
    one = record(root)["dataset_id"]
    named = date(2031, 1, 23)
    path = make_zip(root, {member(20000, "CE", named): [row(date(2031, 1, 20))]}, named)
    assert run(root, path)[0] == 0
    assert record(root)["dataset_id"] not in (one, None)


def another_root(root: Path, name: str) -> Path:
    """A second repository with the same calendar: a separate store."""
    folder = root / name / "config" / "calendars"
    folder.mkdir(parents=True)
    for file, text in CALENDAR.items():
        (folder / file).write_text(text, encoding="utf-8")
    return root / name


def test_the_same_zip_with_another_lot_size_or_other_contents_has_another_id(root: Path) -> None:
    path = simple(root)
    ids = []
    for name, lot in (("a", "65"), ("b", "75")):
        other = another_root(root, name)
        assert run(other, path, lot=lot)[0] == 0
        ids.append(record(other)["dataset_id"])
    changed = make_zip(root, {member(20000, "CE"): [row(DAY1, volume="75")]})
    other = another_root(root, "c")
    assert run(other, changed)[0] == 0
    ids.append(record(other)["dataset_id"])
    assert len(set(ids)) == 3


def test_another_version_of_the_row_rules_gives_another_id(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = simple(root)
    assert run(another_root(root, "a"), path)[0] == 0
    monkeypatch.setattr(tool, "ROW_RULES", "made up")
    assert run(another_root(root, "b"), path)[0] == 0
    assert record(root / "a")["dataset_id"] != record(root / "b")["dataset_id"]


def refused_and_unchanged(root: Path, path: Path, message: str, lot: str = "65") -> None:
    before = (snapshot(root / "data" / "market"), stored(root, DAY1))
    code, said = run(root, path, "--allow-shrink", lot=lot)
    assert code == 1
    assert message in said
    assert (snapshot(root / "data" / "market"), stored(root, DAY1)) == before


def test_a_repeat_import_with_another_lot_size_is_refused(root: Path) -> None:
    path = simple(root)
    assert run(root, path)[0] == 0
    refused_and_unchanged(root, path, "lot size", lot="75")


def test_a_repeat_import_of_a_changed_zip_is_refused(root: Path) -> None:
    assert run(root, simple(root))[0] == 0
    # The same rows and days, one value different.
    changed = make_zip(
        root,
        {
            member(20000, "CE"): [row(DAY1, volume="75"), row(DAY1, "09:16:00"), row(DAY2)],
            member(20000, "PE"): [row(DAY1)],
        },
    )
    refused_and_unchanged(root, changed, "has changed")


def test_an_import_under_other_row_rules_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(root, simple(root))[0] == 0
    monkeypatch.setattr(tool, "ROW_RULES", "made up")
    named = date(2031, 1, 23)
    other = make_zip(root, {member(20000, "CE", named): [row(date(2031, 1, 20))]}, named)
    refused_and_unchanged(root, other, "row rules")


def test_a_record_from_the_first_version_is_refused(root: Path) -> None:
    path = simple(root)
    assert run(root, path)[0] == 0
    held = record(root)
    zips = held["zips"]
    assert isinstance(zips, dict)
    del zips[path.name]["lot_size"]
    file = root / "data" / "market" / "bars" / "option_history" / "import.json"
    file.write_text(json.dumps(held), encoding="utf-8")
    refused_and_unchanged(root, path, "earlier version")


def test_a_second_zip_of_the_same_expiry_is_refused(root: Path) -> None:
    assert run(root, simple(root))[0] == 0
    before = stored(root, DAY1)
    named = date(2031, 1, 10)
    other = make_zip(root, {member(20000, "CE", named): [row(DAY1)]}, named)
    code, said = run(root, other)
    assert code == 1
    assert "already imported" in said
    assert stored(root, DAY1) == before


def test_fewer_rows_than_are_stored_need_allow_shrink(root: Path) -> None:
    assert run(root, simple(root))[0] == 0
    # The record is gone and the data is not: only the store can tell.
    (root / "data" / "market" / "bars" / "option_history" / "import.json").unlink()
    smaller = make_zip(root, {member(20000, "CE"): [row(DAY1), row(DAY2)]})
    code, said = run(root, smaller)
    assert code == 1
    assert "--allow-shrink" in said
    assert record(root)["dataset_id"] is None  # the stored data may now be a mixture
    code, said = run(root, smaller, "--allow-shrink")
    assert code == 0, said
    assert record(root)["dataset_id"] is not None


def test_the_source_folder_is_not_touched(root: Path) -> None:
    path = simple(root)
    source = root / "data" / "optionhistory"
    before = snapshot(source)
    assert run(root, path)[0] == 0
    assert snapshot(source) == before


def test_no_price_and_no_content_is_shown_or_logged(
    root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    bad = [line for lines in DROPPED.values() for line in lines]
    path = make_zip(root, {member(20000, "CE"): [row(DAY1), *bad]})
    code, said = run(root, path)
    assert code == 0, said
    broken = make_zip(root, {member(20000, "CE"): [row(DAY1, prices=("111.150001",) * 4)]})
    code, refused = run(root, broken, "--allow-shrink")
    assert code == 1
    for text in (said, refused, caplog.text):
        for value in (*PRICES, "111.150001", "7500", "made up"):
            assert value not in text


@pytest.mark.parametrize("argv", [[], ["a.zip"], ["a.zip", "--lot-size", "0"], ["a", "b"]])
def test_bad_arguments_are_refused_and_not_echoed(root: Path, argv: list[str]) -> None:
    said: list[str] = []
    assert tool.run(argv, root=root, show=said.append) == 2
    assert said and "a.zip" not in "".join(said)
