"""The history parser and checker, P2-6 step B without the store. Every row, price and holiday here
is made up."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from trading.core.calendar import load_calendar
from trading.core.clock import EXCHANGE_TZ
from trading.tools import history_parser
from trading.tools.history_parser import IndexHistory
from trading.tools.import_history import INDICES

NIFTY = INDICES[0]
CALENDAR = """
kind: sessions
version: "1"
exchange: {exchange}
covers: {{from: 2031-01-01, to: 2031-12-31}}
weekend: [saturday, sunday]
regular: {{open: "09:15", close: "15:30"}}
holidays: [2031-01-08]
special_sessions:
  - {{date: 2031-01-11, kind: muhurat, open: "18:00", close: "19:00"}}
  - {{date: 2031-01-18, kind: dr_drill, open: "09:15", close: "12:30",
     pause: {{from: "10:00", to: "11:30"}}}}
"""
MON, TUE, HOLIDAY, THU = (date(2031, 1, d) for d in (6, 7, 8, 9))
SPECIAL = date(2031, 1, 11)  # a Saturday
TWO_WINDOWS = date(2031, 1, 18)  # a Saturday, 09:15-10:00 and 11:30-12:30
Row = list[Any]


def row(day: date, hhmm: str = "09:15", *prices: Any, volume: Any = 0) -> Row:
    stamp = f"{day.isoformat()}T{hhmm}:00+0530"
    return [stamp, *(prices or (100.05, 101.5, 99.25, 100.75)), volume]


def full_day(day: date, opens: str = "09:15", minutes: int = 375) -> list[Row]:
    start = datetime.fromisoformat(f"{day.isoformat()}T{opens}")
    return [row(day, f"{start + timedelta(minutes=n):%H:%M}") for n in range(minutes)]


class Tree:
    def __init__(self, root: Path) -> None:
        self.root = root
        calendars = root / "config" / "calendars"
        calendars.mkdir(parents=True)
        for exchange in {index.exchange for index in INDICES}:
            path = calendars / f"sessions-{exchange}.yaml"
            path.write_text(CALENDAR.format(exchange=exchange), encoding="utf-8")

    def folder(self, name: str = "NIFTY50") -> Path:
        path = self.root / "data" / "history" / "zerodha" / "minute" / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def save(
        self, rows: Sequence[Row], start: date, end: date, *, name: str = "NIFTY50"
    ) -> None:
        body = {"status": "success", "data": {"candles": list(rows)}}
        (self.folder(name) / f"{start}_{end}.json").write_text(json.dumps(body), encoding="utf-8")

    def read(self) -> IndexHistory:
        calendar = load_calendar(self.root / "config" / "calendars")
        return history_parser.read_index(self.folder(), NIFTY, calendar)

    def run(self, *argv: str) -> tuple[int, str]:
        lines: list[str] = []
        code = history_parser.run(argv, root=self.root, show=lines.append)
        return code, "\n".join(lines)


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path)


# --- Parsing ----------------------------------------------------------------------------


def test_a_start_stamped_candle_becomes_an_end_stamped_bar(tree: Tree) -> None:
    tree.save([row(MON, "09:15"), row(MON, "15:29")], MON, MON)

    (day,) = tree.read().days

    assert day.refused == frozenset()
    first, last = day.bars
    stamp = datetime(2031, 1, 6, 9, 15, tzinfo=EXCHANGE_TZ)
    assert (first.start_ts, first.end_ts, first.ts) == (
        stamp,
        stamp + timedelta(minutes=1),
        stamp + timedelta(minutes=1),
    )
    assert last.end_ts == datetime(2031, 1, 6, 15, 30, tzinfo=EXCHANGE_TZ)
    assert (first.instrument_id, first.timeframe) == (NIFTY.instrument_id, "1m")
    assert (first.open, first.high, first.low, first.close) == (
        Decimal("100.05"),
        Decimal("101.5"),
        Decimal("99.25"),
        Decimal("100.75"),
    )
    assert (first.volume, first.open_interest, first.source, first.is_backfill) == (
        0,
        None,
        "zerodha",
        True,
    )


def test_a_seventh_value_is_the_open_interest(tree: Tree) -> None:
    tree.save([[*row(MON), 12]], MON, MON)

    assert tree.read().days[0].bars[0].open_interest == 12


BAD: dict[str, tuple[list[Row], str]] = {
    "duplicate": ([row(MON), row(MON)], "out of order or duplicated"),
    "unordered": ([row(MON, "09:16"), row(MON, "09:15")], "out of order or duplicated"),
    "seconds": ([[f"{MON}T09:15:30+0530", 1, 1, 1, 1, 0]], "not on a whole minute"),
    "part second": ([[f"{MON}T09:15:00.500+0530", 1, 1, 1, 1, 0]], "not on a whole minute"),
    "zero price": ([row(MON, "09:15", 1, 1, 0, 1)], "not positive"),
    "negative price": ([row(MON, "09:15", -1, 1, -1, 1)], "not positive"),
    "high below open": ([row(MON, "09:15", 5, 4, 1, 2)], "high or low"),
    "high below close": ([row(MON, "09:15", 2, 4, 1, 5)], "high or low"),
    "low above open": ([row(MON, "09:15", 2, 9, 3, 4)], "high or low"),
    "low above close": ([row(MON, "09:15", 4, 9, 3, 2)], "high or low"),
    "text price": ([row(MON, "09:15", "1", 1, 1, 1)], "does not fit"),
    "true price": ([row(MON, "09:15", True, 1, 1, 1)], "does not fit"),
    "not a number": ([row(MON, "09:15", float("nan"), 1, 1, 1)], "does not fit"),
    "negative volume": ([row(MON, volume=-1)], "does not fit"),
    "part volume": ([row(MON, volume=1.5)], "does not fit"),
    "five values": ([row(MON)[:5]], "does not fit"),
    "no offset": ([[f"{MON}T09:15:00", 1, 1, 1, 1, 0]], "does not fit"),
}


@pytest.mark.parametrize("case", BAD)
def test_bad_data_refuses_the_whole_day(tree: Tree, case: str) -> None:
    rows, reason = BAD[case]
    tree.save(rows, MON, MON)
    tree.save([row(TUE)], TUE, TUE)

    bad, good = tree.read().days

    assert bad.day == MON
    assert bad.bars == ()
    assert any(reason in said for said in bad.refused), bad.refused
    assert len(good.bars) == 1


def test_one_bad_candle_takes_the_good_ones_of_its_day_with_it(tree: Tree) -> None:
    tree.save([row(MON, "09:15"), row(MON, "09:16", 1, 1, 0, 1), row(MON, "09:17")], MON, MON)

    (day,) = tree.read().days

    assert day.bars == ()
    assert day.candles == 3


def times(stamps: Sequence[datetime]) -> list[str]:
    return [stamp.strftime("%H:%M") for stamp in stamps]


def test_a_day_the_calendar_calls_closed_has_no_bars(tree: Tree) -> None:
    tree.save([row(HOLIDAY, "18:15"), row(HOLIDAY, "18:16")], HOLIDAY, HOLIDAY)

    (day,) = tree.read().days

    assert (day.refused, day.bars, day.candles) == (frozenset(), (), 2)
    assert times(day.outside) == ["18:15", "18:16"]
    assert day.first is not None and day.last is not None
    assert times([day.first, day.last]) == ["18:15", "18:16"]
    assert day.missing_minutes is None  # the calendar does not say what was expected


def test_one_candle_outside_the_calendars_hours_takes_the_whole_day(tree: Tree) -> None:
    tree.save([row(MON, "09:14"), row(MON, "09:15"), row(MON, "15:30")], MON, MON)

    (day,) = tree.read().days

    assert (day.refused, day.bars) == (frozenset(), ())
    assert times(day.outside) == ["09:14", "15:30"]
    assert day.first is not None and day.last is not None
    assert times([day.first, day.last]) == ["09:14", "15:30"]  # of the day, not only outside


def test_a_special_session_uses_its_own_hours(tree: Tree) -> None:
    tree.save([row(SPECIAL, "18:00")], SPECIAL, SPECIAL)

    (day,) = tree.read().days

    assert (day.refused, day.outside) == (frozenset(), ())


def test_the_pause_of_a_session_is_outside_it_and_not_missing(tree: Tree) -> None:
    both = full_day(TWO_WINDOWS, minutes=45) + full_day(TWO_WINDOWS, "11:30", 60)
    tree.save(both, TWO_WINDOWS, TWO_WINDOWS)

    (day,) = tree.read().days

    assert (day.refused, day.outside, day.missing_minutes) == (frozenset(), (), 0)
    assert len(day.bars) == 105


def test_a_candle_in_the_pause_is_outside_the_session(tree: Tree) -> None:
    tree.save([row(TWO_WINDOWS, "09:59"), row(TWO_WINDOWS, "10:00")], TWO_WINDOWS, TWO_WINDOWS)

    (day,) = tree.read().days

    assert [stamp.strftime("%H:%M") for stamp in day.outside] == ["10:00"]
    assert day.missing_minutes == 104


def test_before_the_calendar_only_a_weekday_in_regular_hours_is_explained(tree: Tree) -> None:
    friday, saturday, monday = (date(2030, 12, d) for d in (27, 28, 30))
    for day, hhmm in ((friday, "15:29"), (saturday, "09:15"), (monday, "18:00")):
        tree.save([row(day, hhmm)], day, day)

    first, second, third = tree.read().days

    assert (len(first.bars), first.outside) == (1, ())
    assert (second.bars, times(second.outside), second.missing_minutes) == ((), ["09:15"], None)
    assert (third.bars, times(third.outside), third.missing_minutes) == ((), ["18:00"], None)


def test_after_the_calendar_ends_no_day_is_explained(tree: Tree) -> None:
    monday = date(2032, 1, 5)
    tree.save([row(monday)], monday, monday)

    (day,) = tree.read().days

    assert (day.bars, times(day.outside)) == ((), ["09:15"])


def test_a_bad_candle_outside_the_hours_still_refuses_the_day(tree: Tree) -> None:
    tree.save([row(HOLIDAY, "18:15", 1, 1, 0, 1)], HOLIDAY, HOLIDAY)

    (day,) = tree.read().days

    assert day.bars == ()
    assert day.refused == {"a price that is not positive"}


# --- Files ------------------------------------------------------------------------------


def test_overlapping_files_are_reported_and_their_shared_day_refused(tree: Tree) -> None:
    tree.save([row(MON), row(TUE)], MON, TUE)
    tree.save([row(TUE), row(THU)], TUE, THU)

    history = tree.read()

    assert history.overlaps == [f"{MON}_{TUE} and {TUE}_{THU}"]
    assert [(day.day, bool(day.refused)) for day in history.days] == [
        (MON, False),
        (TUE, True),
        (THU, False),
    ]


def test_what_cannot_be_read_is_counted(tree: Tree) -> None:
    tree.save([row(MON), row(THU), ["soon", 1, 1, 1, 1, 0]], MON, TUE)
    (tree.folder() / f"{THU}_{THU}.json").write_text("{not json", encoding="utf-8")
    (tree.folder() / f"{SPECIAL}_{SPECIAL}.x.unexpected").write_text("{}", encoding="utf-8")

    history = tree.read()

    assert history.files == 2
    assert history.unreadable_files == 1
    assert history.unexpected_files == 1
    assert history.unplaced_candles == 2  # one outside its file's range, one without a date
    assert [day.day for day in history.days] == [MON]


# --- The report -------------------------------------------------------------------------


def test_the_report_gives_counts_and_dates(tree: Tree) -> None:
    before = date(2030, 12, 27)  # a Friday; 30 and 31 December are left without candles
    saturday = date(2030, 12, 28)
    tree.save([row(before), row(saturday)], before, date(2030, 12, 31))
    tree.save(
        [*full_day(MON), *full_day(HOLIDAY, minutes=2), *full_day(SPECIAL, "18:00", 50)],
        date(2031, 1, 1),
        SPECIAL,
    )
    for name in ("INDIAVIX", "SENSEX"):
        if any(index.name == name for index in INDICES):
            tree.save([row(SPECIAL, "18:00")], SPECIAL, SPECIAL, name=name)

    code, output = tree.run()

    assert code == 1  # calendar sessions without candles
    lines = output.splitlines()
    assert "NIFTY50: files: 2" in lines
    assert "NIFTY50: days with candles: 5, candles: 429, 2030-12-27 to 2031-01-11" in lines
    assert "NIFTY50: days accepted: 3, candles: 426" in lines
    assert "NIFTY50: days refused: 0 (known: 0, new: 0)" in lines
    assert "NIFTY50: days the calendar does not explain, not stored: 2" in lines
    assert "NIFTY50: not stored: 2030-12-28 Saturday, 1 candles, first 09:15, last 09:15" in lines
    assert (
        "NIFTY50: not stored: 2031-01-08 Wednesday, 2 candles, first 09:15, last 09:16"
    ) in lines
    assert "NIFTY50: weekdays without candles between the first and last day: 8" in lines
    assert (
        "NIFTY50: missing minutes on accepted days: 384 in all; days complete: 1, "
        "1 to 5 missing: 0, 6 to 30: 1, 31 to 120: 0, over 120: 1; "
        "most: 374 on 2030-12-27"
    ) in lines
    assert "NIFTY50: overlapping or duplicate ranges between saved files: 0" in lines
    assert (
        "NIFTY50: from 2031-01-01, calendar sessions with no candles: 6: "
        "2031-01-01 2031-01-02 2031-01-03 2031-01-07 2031-01-09 2031-01-10"
    ) in lines
    assert (
        "NIFTY50: before 2031-01-01 (calendar not available), weekdays without candles: 2: "
        "2030-12-30 2030-12-31"
    ) in lines
    assert "SENSEX: calendar: BSE, status: not given" in lines
    for price in ("100.05", "101.5", "99.25", "100.75"):
        assert price not in output


def test_refused_days_are_listed_in_runs_of_dates(tree: Tree) -> None:
    def off(day: date, second: str) -> Row:
        return [f"{day}T09:15:{second}+0530", 1, 1, 1, 1, 0]

    friday, next_monday = date(2031, 1, 10), date(2031, 1, 13)
    tree.save(
        [
            off(MON, "59"),
            row(MON, "09:16"),
            off(TUE, "01"),
            off(TUE, "59"),
            row(THU, "09:15", 5, 4, 1, 2),
            off(friday, "00.250"),
            row(next_monday),
        ],
        MON,
        next_monday,
    )

    _, output = tree.run()
    lines = output.splitlines()

    assert "NIFTY50: days refused: 4 (known: 0, new: 4)" in lines
    assert (
        "NIFTY50: refused (new) 2031-01-06 to 2031-01-07 (2 days): "
        "a timestamp not on a whole minute; candles off the minute: 3 of 4, "
        "by second: :01 1, :59 2; with a part of a second: 0"
    ) in lines
    assert (
        "NIFTY50: refused (new) 2031-01-09 (1 day): high or low does not contain open and close"
    ) in lines
    assert (
        "NIFTY50: refused (new) 2031-01-10 (1 day): a timestamp not on a whole minute; "
        "candles off the minute: 1 of 1, by second: :00 1; with a part of a second: 1 (.250000 1)"
    ) in lines
    assert (
        "NIFTY50: candles off the minute, all days: 4, by second: :00 1, :01 1, :59 2; "
        "with a part of a second: 1 (.250000 1)"
    ) in lines


def test_a_day_with_a_candle_outside_its_session_says_how_many(tree: Tree) -> None:
    tree.save([row(THU, "09:15"), row(THU, "18:00")], THU, THU)
    tree.save([row(HOLIDAY, "18:15", 1, 1, 0, 1)], HOLIDAY, HOLIDAY)

    _, output = tree.run()
    lines = output.splitlines()

    assert (
        "NIFTY50: not stored: 2031-01-09 Thursday, 2 candles, first 09:15, last 18:00; "
        "outside the session: 1"
    ) in lines
    assert (
        "NIFTY50: not stored: 2031-01-08 Wednesday, 1 candles, first 18:15, last 18:15; "
        "also refused"
    ) in lines


def test_an_unexplained_day_alone_does_not_fail_the_run(tree: Tree) -> None:
    saturday = date(2031, 1, 4)
    for index in INDICES:
        tree.save([row(saturday)], saturday, saturday, name=index.name)
        tree.save(full_day(MON), MON, MON, name=index.name)

    code, output = tree.run()

    assert code == 0, output
    assert "NIFTY50: days the calendar does not explain, not stored: 1" in output


def test_a_known_unexplained_day_is_said_to_be_one(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    known = history_parser.KnownDay("SENSEX", HOLIDAY, 2, "made-up reason")
    monkeypatch.setattr(history_parser, "KNOWN_UNEXPLAINED", (known,))
    for name in ("SENSEX", "NIFTY50"):
        rows = [row(HOLIDAY, "14:21"), row(HOLIDAY, "14:22")]
        tree.save(rows, HOLIDAY, HOLIDAY, name=name)

    _, output = tree.run()
    said = "2031-01-08 Wednesday, 2 candles, first 14:21, last 14:22"

    assert f"SENSEX: not stored: {said}; known issue: made-up reason" in output.splitlines()
    assert f"NIFTY50: not stored: {said}" in output.splitlines()


def test_the_known_unexplained_day_of_sensex() -> None:
    expected = history_parser.KnownDay("SENSEX", date(2022, 8, 9), 4, "candles on a holiday")

    assert (expected,) == history_parser.KNOWN_UNEXPLAINED


def off_minute(day: date) -> Row:
    return [f"{day}T09:15:01+0530", 1, 1, 1, 1, 0]


def high_low(day: date) -> Row:
    return row(day, "09:15", 5, 4, 1, 2)


def test_known_refused_days_are_said_apart_and_do_not_fail_the_run(tree: Tree) -> None:
    first, last = date(2015, 6, 22), date(2015, 11, 13)
    vix_first, vix_last = date(2018, 12, 10), date(2019, 1, 22)
    # only days before the calendar begins, so that no session of it is found to be absent
    tree.save([row(first)], first, first, name="SENSEX")
    for name in ("NIFTY50", "INDIAVIX"):
        tree.save([off_minute(first)], first, first, name=name)
        tree.save([off_minute(last)], last, last, name=name)
    tree.save([high_low(vix_first)], vix_first, vix_first, name="INDIAVIX")
    tree.save([high_low(vix_last)], vix_last, vix_last, name="INDIAVIX")

    code, output = tree.run()
    lines = output.splitlines()

    assert code == 0, output
    assert "NIFTY50: days refused: 2 (known: 2, new: 0)" in lines
    assert "INDIAVIX: days refused: 4 (known: 4, new: 0)" in lines
    assert any(line.startswith("INDIAVIX: refused (known) 2018-12-10") for line in lines)
    assert not any("(new)" in line for line in lines)


def test_only_a_new_refused_day_fails_the_run(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = date(2030, 12, 27)  # before the calendar begins
    known = history_parser.Known(("NIFTY50",), day, day, history_parser.OFF_MINUTE)
    monkeypatch.setattr(history_parser, "KNOWN_REFUSED", (known,))
    for name in ("INDIAVIX", "SENSEX"):
        tree.save([row(day)], day, day, name=name)
    tree.save([off_minute(day)], day, day)
    assert tree.run()[0] == 0

    for changed in ([high_low(day)], [[f"{day}T09:15:01+0530", 5, 4, 1, 2, 0]]):
        tree.save(changed, day, day)  # another reason, then a second reason beside the known
        code, output = tree.run()
        assert code == 1
        assert "NIFTY50: days refused: 1 (known: 0, new: 1)" in output.splitlines()


@pytest.mark.parametrize(
    ("name", "day", "known"),
    [
        ("NIFTY50", date(2015, 6, 19), False),
        ("NIFTY50", date(2015, 11, 16), False),
        ("SENSEX", date(2015, 6, 22), False),
    ],
)
def test_the_known_ranges_are_exact(tree: Tree, name: str, day: date, known: bool) -> None:
    tree.save([off_minute(day)], day, day, name=name)

    _, output = tree.run()

    assert f"{name}: days refused: 1 (known: {int(known)}, new: {int(not known)})" in output


def test_a_vix_high_low_range_does_not_excuse_nifty(tree: Tree) -> None:
    day = date(2018, 12, 10)
    tree.save([high_low(day)], day, day)

    _, output = tree.run()

    assert "NIFTY50: days refused: 1 (known: 0, new: 1)" in output


def test_missing_data_alone_fails_the_run(tree: Tree) -> None:
    for index in INDICES:
        tree.save(full_day(MON), MON, MON, name=index.name)
    assert tree.run()[0] == 0

    for index in INDICES:
        tree.save(full_day(THU), TUE, THU, name=index.name)

    code, output = tree.run()

    assert code == 1
    assert "calendar sessions with no candles: 1: 2031-01-07" in output


def test_an_index_without_files_is_said_and_fails(tree: Tree) -> None:
    code, output = tree.run()

    assert code == 1
    assert "NIFTY50: no files" in output.splitlines()


def test_it_writes_nothing(tree: Tree) -> None:
    tree.save([row(MON)], MON, MON)
    before = {path: path.stat().st_mtime_ns for path in tree.root.rglob("*")}

    tree.run()

    assert {path: path.stat().st_mtime_ns for path in tree.root.rglob("*")} == before


def test_no_argument_is_accepted(tree: Tree) -> None:
    assert tree.run("--write") == (1, "error: BadArguments")


def test_a_failure_shows_its_type_only(tmp_path: Path) -> None:
    lines: list[str] = []

    assert history_parser.run((), root=tmp_path, show=lines.append) == 1
    assert lines == ["error: CalendarError"]
