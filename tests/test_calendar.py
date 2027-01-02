"""Trading calendar (task P0-5).

Every date, time and weekday here is FAKE test data, except in the last section, which checks the
committed files in config/calendars/.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest

from trading.core.calendar import CalendarError, FileCalendar, Provenance, load_calendar
from trading.core.clock import EXCHANGE_TZ
from trading.core.errors import SafeMessageError
from trading.core.interfaces import Calendar
from trading.core.models import TradingSession
from trading.core.types import SessionKind

ROOT = Path(__file__).resolve().parents[1]
FAKE = ROOT / "tests" / "fixtures" / "calendars"


def at(month: int, day: int, hour: int = 10, minute: int = 0) -> datetime:
    return datetime(2031, month, day, hour, minute, tzinfo=EXCHANGE_TZ)


def d(month: int, day: int) -> date:
    return date(2031, month, day)


@pytest.fixture(scope="module")
def cal() -> FileCalendar:
    return load_calendar(FAKE, allow_fake=True)


# --- Sessions ---------------------------------------------------------------------------


def test_the_file_calendar_is_a_calendar(cal: FileCalendar) -> None:
    assert isinstance(cal, Calendar)
    assert issubclass(CalendarError, SafeMessageError)


def test_a_regular_session(cal: FileCalendar) -> None:
    assert cal.session("NSE", d(1, 2)) == TradingSession("NSE", d(1, 2), at(1, 2, 10), at(1, 2, 16))


@pytest.mark.parametrize("day", [d(1, 4), d(1, 5), d(1, 14)])  # Saturday, Sunday, holiday
def test_weekends_and_holidays_have_no_session(cal: FileCalendar, day: date) -> None:
    assert cal.session("NSE", day) is None
    assert not cal.is_open("NSE", datetime.combine(day, time(12), EXCHANGE_TZ))


def test_nse_and_bse_holidays_and_hours_differ(cal: FileCalendar) -> None:
    assert cal.session("NSE", d(1, 14)) is None
    assert cal.session("BSE", d(1, 14)) is not None
    assert cal.session("BSE", d(1, 20)) is None
    assert cal.session("NSE", d(1, 20)) is not None
    assert not cal.is_open("BSE", at(1, 2, 10, 30))
    assert cal.is_open("NSE", at(1, 2, 10, 30))


def test_a_special_session_on_a_weekend(cal: FileCalendar) -> None:
    assert cal.session("NSE", d(2, 16)) == TradingSession(
        "NSE", d(2, 16), at(2, 16, 12), at(2, 16, 13)
    )
    assert cal.is_open("NSE", at(2, 16, 12, 30))
    assert cal.session("BSE", d(2, 16)) is None


def test_a_special_session_on_a_holiday_replaces_the_hours(cal: FileCalendar) -> None:
    assert not cal.is_open("NSE", at(4, 9, 12))
    assert cal.is_open("NSE", at(4, 9, 18, 30))


def test_is_open_includes_the_open_and_excludes_the_close(cal: FileCalendar) -> None:
    assert not cal.is_open("NSE", at(1, 2, 9, 59))
    assert cal.is_open("NSE", at(1, 2, 10))
    assert cal.is_open("NSE", at(1, 2, 15, 59))
    assert not cal.is_open("NSE", at(1, 2, 16))


def test_a_timestamp_in_another_zone_is_converted(cal: FileCalendar) -> None:
    assert cal.is_open("NSE", datetime(2031, 1, 2, 4, 30, tzinfo=UTC))  # 10:00 IST
    assert not cal.is_open("NSE", datetime(2031, 1, 2, 10, 30, tzinfo=UTC))  # 16:00 IST


def test_a_naive_timestamp_is_refused(cal: FileCalendar) -> None:
    with pytest.raises(ValueError, match="timezone"):
        cal.is_open("NSE", datetime(2031, 1, 2, 11))
    with pytest.raises(ValueError, match="timezone"):
        cal.next_expiry("FAKEIDX", "weekly_nearest", datetime(2031, 1, 2, 11))


def test_trading_days_are_inclusive(cal: FileCalendar) -> None:
    assert list(cal.trading_days("NSE", d(1, 10), d(1, 15))) == [d(1, 10), d(1, 13), d(1, 15)]
    assert list(cal.trading_days("NSE", d(2, 14), d(2, 17))) == [d(2, 14), d(2, 16), d(2, 17)]
    assert list(cal.trading_days("NSE", d(1, 15), d(1, 10))) == []


def test_previous_and_next_trading_day_are_strict(cal: FileCalendar) -> None:
    assert cal.next_trading_day("NSE", d(1, 13)) == d(1, 15)
    assert cal.previous_trading_day("NSE", d(1, 15)) == d(1, 13)
    assert cal.previous_trading_day("NSE", d(2, 17)) == d(2, 16)
    assert cal.next_trading_day("NSE", d(1, 3)) == d(1, 6)


# --- Expiries ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        ("weekly_nearest", d(1, 8)),
        ("weekly_next", d(1, 15)),
        ("monthly_nearest", d(1, 28)),  # the 29th is a holiday
        ("monthly_next_distinct", d(1, 28)),
    ],
)
def test_each_expiry_rule(cal: FileCalendar, rule: str, expected: date) -> None:
    assert cal.next_expiry("FAKEIDX", rule, at(1, 2)) == expected


@pytest.mark.parametrize("ts", [at(1, 16), at(1, 23)])  # monthly is weekly_next, then nearest
def test_monthly_next_distinct_skips_a_date_the_weeklies_give(
    cal: FileCalendar, ts: datetime
) -> None:
    assert cal.next_expiry("FAKEIDX", "monthly_nearest", ts) == d(1, 28)
    assert cal.next_expiry("FAKEIDX", "monthly_next_distinct", ts) == d(2, 26)


def test_an_expiry_on_a_holiday_moves_back_past_every_closed_day(cal: FileCalendar) -> None:
    assert cal.next_expiry("FAKEIDX", "weekly_nearest", at(2, 27)) == d(3, 3)


def test_a_holiday_with_a_special_session_still_moves_the_expiry(cal: FileCalendar) -> None:
    assert cal.next_expiry("FAKEIDX", "weekly_nearest", at(4, 3)) == d(4, 8)


def test_each_exchange_uses_its_own_holidays(cal: FileCalendar) -> None:
    assert cal.next_expiry("FAKEBSE", "weekly_nearest", at(1, 14)) == d(1, 17)
    assert cal.next_expiry("FAKEBSE", "weekly_next", at(1, 14)) == d(1, 27)


def test_an_expiry_can_move_to_a_special_weekend_session(cal: FileCalendar) -> None:
    assert cal.next_expiry("FAKEBSE", "weekly_nearest", at(3, 11)) == d(3, 16)


def test_today_is_returned_until_the_expiry_session_closes(cal: FileCalendar) -> None:
    for ts in (at(1, 8, 0), at(1, 8, 15, 59)):
        assert cal.next_expiry("FAKEIDX", "weekly_nearest", ts) == d(1, 8)
    assert cal.next_expiry("FAKEIDX", "weekly_nearest", at(1, 8, 16)) == d(1, 15)


def test_the_close_of_a_shifted_expiry_day_counts(cal: FileCalendar) -> None:
    assert cal.next_expiry("FAKEIDX", "monthly_nearest", at(1, 28, 15, 59)) == d(1, 28)
    assert cal.next_expiry("FAKEIDX", "monthly_nearest", at(1, 28, 16)) == d(2, 26)


def test_a_rule_change_applies_from_its_effective_date(cal: FileCalendar) -> None:
    assert cal.next_expiry("FAKEIDX", "weekly_nearest", at(6, 19)) == d(6, 25)
    assert cal.next_expiry("FAKEIDX", "weekly_next", at(6, 19)) == d(7, 4)
    assert cal.next_expiry("FAKEIDX", "monthly_nearest", at(6, 26)) == d(7, 25)


def test_an_underlying_with_only_monthly_expiries(cal: FileCalendar) -> None:
    for rule in ("monthly_nearest", "monthly_next_distinct"):
        assert cal.next_expiry("FAKEMONTHLY", rule, at(1, 2)) == d(1, 31)
    assert cal.next_expiry("FAKEMONTHLY", d(1, 31), at(1, 2)) == d(1, 31)
    with pytest.raises(CalendarError, match="weekly"):
        cal.next_expiry("FAKEMONTHLY", "weekly_nearest", at(1, 2))


@pytest.mark.parametrize("day", [d(1, 15), d(1, 28), d(2, 26)])
def test_an_explicit_expiry_date_is_returned(cal: FileCalendar, day: date) -> None:
    assert cal.next_expiry("FAKEIDX", day, at(1, 2)) == day


@pytest.mark.parametrize(
    "day",
    [
        d(1, 9),  # not an expiry weekday
        d(1, 29),  # holiday: the expiry moved
        d(1, 1),  # already expired
        d(7, 2),  # old weekday after the rule change
    ],
)
def test_an_explicit_date_that_is_not_an_expiry_raises(cal: FileCalendar, day: date) -> None:
    with pytest.raises(CalendarError, match="not an expiry"):
        cal.next_expiry("FAKEIDX", day, at(1, 2))


def test_an_unknown_rule_raises_without_echoing_it(cal: FileCalendar) -> None:
    for rule in ("weekly_third", datetime(2031, 1, 8, tzinfo=EXCHANGE_TZ)):
        with pytest.raises(CalendarError, match="unknown expiry rule") as caught:
            cal.next_expiry("FAKEIDX", rule, at(1, 2))
        assert "third" not in str(caught.value)


# --- Uncovered data ---------------------------------------------------------------------


@pytest.mark.parametrize("day", [date(2030, 12, 31), date(2032, 1, 1)])
def test_an_uncovered_date_raises(cal: FileCalendar, day: date) -> None:
    with pytest.raises(CalendarError, match="covered"):
        cal.session("NSE", day)
    with pytest.raises(CalendarError, match="covered"):
        cal.is_open("NSE", datetime.combine(day, time(12), EXCHANGE_TZ))
    with pytest.raises(CalendarError, match="covered"):
        cal.trading_days("NSE", day, day)


def test_stepping_outside_the_covered_range_raises(cal: FileCalendar) -> None:
    with pytest.raises(CalendarError, match="covered"):
        cal.previous_trading_day("NSE", d(1, 1))
    with pytest.raises(CalendarError, match="covered"):
        cal.next_trading_day("NSE", d(12, 31))


@pytest.mark.parametrize(
    "rule", ["weekly_nearest", "monthly_nearest", "monthly_next_distinct", date(2032, 1, 2)]
)
def test_an_expiry_beyond_the_covered_range_raises(
    cal: FileCalendar, rule: str | date
) -> None:
    with pytest.raises(CalendarError):
        cal.next_expiry("FAKEIDX", rule, at(12, 29))


def test_an_unknown_exchange_or_underlying_raises(cal: FileCalendar) -> None:
    with pytest.raises(CalendarError, match="MCX"):
        cal.session("MCX", d(1, 2))
    with pytest.raises(CalendarError, match="UNLISTED"):
        cal.next_expiry("UNLISTED", "weekly_nearest", at(1, 2))


# --- Loading ----------------------------------------------------------------------------

SESSIONS = """\
kind: sessions
version: "1"
exchange: NSE
covers: {from: 2031-01-01, to: 2031-12-31}
weekend: [saturday, sunday]
regular: {open: "10:00", close: "16:00"}
holidays: [2031-01-14]
"""
RULES = """\
kind: expiry_rules
version: "1"
underlying: FAKEIDX
exchange: NSE
rules:
  - {effective_from: 2031-02-01, weekly: wednesday, monthly: wednesday}
"""


def write(folder: Path, sessions: str = SESSIONS, rules: str = RULES) -> Path:
    (folder / "sessions.yaml").write_text(sessions, encoding="utf-8")
    (folder / "rules.yaml").write_text(rules, encoding="utf-8")
    return folder


def test_unmarked_files_load_without_asking_for_fake_data(tmp_path: Path) -> None:
    assert load_calendar(write(tmp_path)).session("NSE", d(1, 14)) is None


def test_a_date_before_the_first_rule_raises(tmp_path: Path) -> None:
    calendar = load_calendar(write(tmp_path))
    with pytest.raises(CalendarError, match="no expiry rule"):
        calendar.next_expiry("FAKEIDX", "weekly_nearest", at(1, 2))


def test_fake_files_are_refused_unless_asked_for() -> None:
    with pytest.raises(CalendarError, match="FAKE"):
        load_calendar(FAKE)


def test_a_file_marked_fake_is_refused_whatever_its_name(tmp_path: Path) -> None:
    with pytest.raises(CalendarError, match="FAKE"):
        load_calendar(write(tmp_path, SESSIONS + "fake: true\n"))
    with pytest.raises(CalendarError, match="FAKE_"):
        load_calendar(tmp_path, allow_fake=True)


@pytest.mark.parametrize("allow_fake", [False, True])
def test_a_fake_named_file_without_the_mark_is_refused(tmp_path: Path, allow_fake: bool) -> None:
    write(tmp_path)
    (tmp_path / "sessions.yaml").rename(tmp_path / "FAKE_sessions.yaml")
    with pytest.raises(CalendarError, match="fake: true"):
        load_calendar(tmp_path, allow_fake=allow_fake)


def test_the_committed_calendar_folder_holds_no_fake_data() -> None:
    folder = ROOT / "config" / "calendars"
    assert (folder / "README.md").is_file()
    for file in folder.glob("*.y*ml"):
        assert not file.name.startswith("FAKE")
        assert "fake: true" not in file.read_text(encoding="utf-8")


def test_a_missing_or_empty_folder_raises(tmp_path: Path) -> None:
    for folder in (tmp_path, tmp_path / "absent"):
        with pytest.raises(CalendarError, match="no calendar files"):
            load_calendar(folder)


PAUSED = (
    'holidays: [2031-01-14]\nspecial_sessions:\n  - {date: 2031-01-11, kind: dr_drill, '
    'open: "09:15", close: "12:30", pause: {from: "10:00", to: "11:30"}}\n'
)


def with_special(tmp_path: Path, old: str = "", new: str = "") -> FileCalendar:
    assert old in PAUSED
    text = SESSIONS.replace("holidays: [2031-01-14]\n", PAUSED.replace(old, new) if old else PAUSED)
    return load_calendar(write(tmp_path, text))


def test_a_special_session_has_a_kind_and_may_have_a_pause(tmp_path: Path) -> None:
    saturday = date(2031, 1, 11)
    calendar = with_special(tmp_path)

    session = calendar.session("NSE", saturday)
    assert session is not None
    assert session.kind is SessionKind.DR_DRILL
    assert session.pause is not None
    assert [f"{t:%H:%M}" for t in session.pause] == ["10:00", "11:30"]
    assert [(f"{a:%H:%M}", f"{b:%H:%M}") for a, b in session.windows] == [
        ("09:15", "10:00"),
        ("11:30", "12:30"),
    ]


@pytest.mark.parametrize(
    ("hhmm", "is_open"),
    [
        ("09:14", False),
        ("09:15", True),
        ("09:59", True),
        ("10:00", False),
        ("11:29", False),
        ("11:30", True),
        ("12:29", True),
        ("12:30", False),
    ],
)
def test_the_exchange_is_not_open_during_a_pause(
    tmp_path: Path, hhmm: str, is_open: bool
) -> None:
    ts = datetime.combine(date(2031, 1, 11), time.fromisoformat(hhmm), EXCHANGE_TZ)
    assert with_special(tmp_path).is_open("NSE", ts) is is_open


def test_a_normal_day_is_regular_and_has_no_pause(tmp_path: Path) -> None:
    session = with_special(tmp_path).session("NSE", date(2031, 1, 13))
    assert session is not None
    assert (session.kind, session.pause) == (SessionKind.REGULAR, None)
    assert session.windows == ((session.open, session.close),)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("kind: dr_drill, ", "", "kind"),
        ("kind: dr_drill", "kind: holiday_trading", "kind"),
        ('from: "10:00"', 'from: "09:15"', "inside"),
        ('to: "11:30"', 'to: "12:30"', "inside"),
        ('from: "10:00"', 'from: "11:30"', "before"),
        ('from: "10:00", ', "", "from"),
    ],
)
def test_a_bad_special_session_is_refused(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    with pytest.raises(CalendarError, match=message):
        with_special(tmp_path, old, new)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('version: "1"\n', "", "version"),
        ("holidays: [2031-01-14]\n", "", "holidays"),
        ("holidays:", "holiday:", "holiday"),
        ("holidays: [2031-01-14]", "holidays: [2030-01-14]", "outside"),
        ("holidays: [2031-01-14]", "holidays: [2031-01-14, 2031-01-14]", "twice"),
        ("holidays: [2031-01-14]", "holidays: [20310114]", "holidays"),
        ('open: "10:00"', "open: 10:00", "HH:MM"),  # YAML reads this as the number 600
        ('open: "10:00"', 'open: "16:00"', "before"),
        ("to: 2031-12-31", "to: 2030-12-31", "covers"),
        ("[saturday, sunday]", "[saturday, funday]", "weekend"),
        ("kind: sessions", "kind: holidays", "kind"),
        ("holidays: [2031-01-14]\n", "holidays: [2031-01-14]\nholidays: []\n", "duplicate"),
        ("holidays: [2031-01-14]", "holidays: [", "YAML"),
        ("holidays: [2031-01-14]", "holidays: [2031-02-30]", "YAML"),
    ],
)
def test_a_bad_sessions_file_is_refused(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    assert old in SESSIONS
    with pytest.raises(CalendarError, match=message) as caught:
        load_calendar(write(tmp_path, SESSIONS.replace(old, new)))
    assert "sessions.yaml" in str(caught.value)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('version: "1"\n', "", "version"),
        ("effective_from: 2031-02-01, ", "", "effective_from"),
        (", weekly: wednesday, monthly: wednesday", "", "weekly or monthly"),
        ("2031-02-01", "2031-02-02", "first of a month"),
        ("monthly: wednesday}", "monthly: wednesday}\n  - {effective_from: 2031-02-01, "
         "weekly: friday}", "ascending"),
        ("exchange: NSE", "exchange: MCX", "no sessions file"),
    ],
)
def test_a_bad_rules_file_is_refused(tmp_path: Path, old: str, new: str, message: str) -> None:
    assert old in RULES
    with pytest.raises(CalendarError, match=message):
        load_calendar(write(tmp_path, rules=RULES.replace(old, new)))


def test_a_weekly_change_may_start_on_any_day(tmp_path: Path) -> None:
    rules = RULES + "  - {effective_from: 2031-03-12, weekly: friday, monthly: wednesday}\n"
    calendar = load_calendar(write(tmp_path, rules=rules))
    assert calendar.next_expiry("FAKEIDX", "weekly_nearest", at(3, 12)) == d(3, 14)


@pytest.mark.parametrize("text", [SESSIONS, RULES])
def test_two_files_for_one_exchange_or_underlying_are_refused(tmp_path: Path, text: str) -> None:
    write(tmp_path)
    (tmp_path / "again.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(CalendarError, match="second"):
        load_calendar(tmp_path)


def test_a_load_error_does_not_quote_the_file(tmp_path: Path) -> None:
    text = SESSIONS + "note: hunter2-value\n"
    with pytest.raises(CalendarError) as caught:
        load_calendar(write(tmp_path, text))
    assert "hunter2" not in str(caught.value)
    assert caught.value.__context__ is None


# --- Provenance -------------------------------------------------------------------------

PROVENANCE = """\
status: draft_awaiting_owner_check
prepared: 2031-01-01
sources: [circular one, circular two]
notes: [check again]
"""


def test_provenance_keys_are_accepted_and_reported(tmp_path: Path) -> None:
    calendar = load_calendar(write(tmp_path, SESSIONS + PROVENANCE, RULES))
    by_file = {item.file: item for item in calendar.provenance}
    assert by_file["sessions.yaml"] == Provenance(
        file="sessions.yaml",
        subject="NSE",
        version="1",
        status="draft_awaiting_owner_check",
        prepared=date(2031, 1, 1),
        sources=("circular one", "circular two"),
        notes=("check again",),
        covers_from=date(2031, 1, 1),
        covers_to=date(2031, 12, 31),
    )
    assert by_file["rules.yaml"] == Provenance("rules.yaml", "FAKEIDX", "1")


# --- The committed files: real data. The owner has checked 2027 for NSE and NIFTY only -----

CLOSED_WEEKDAYS_2027 = {
    date(2027, 1, 26),
    date(2027, 3, 10),
    date(2027, 3, 22),
    date(2027, 3, 26),
    date(2027, 4, 14),
    date(2027, 4, 15),
    date(2027, 4, 19),
    date(2027, 5, 17),
    date(2027, 6, 16),
    date(2027, 10, 29),
}
MONTHLY_2027 = {
    "NIFTY": [
        "2027-01-25", "2027-02-23", "2027-03-30", "2027-04-27", "2027-05-25", "2027-06-29",
        "2027-07-27", "2027-08-31", "2027-09-28", "2027-10-26", "2027-11-30", "2027-12-28",
    ],
    "SENSEX": [
        "2027-01-28", "2027-02-25", "2027-03-25", "2027-04-29", "2027-05-27", "2027-06-24",
        "2027-07-29", "2027-08-26", "2027-09-30", "2027-10-28", "2027-11-25", "2027-12-30",
    ],
}


@pytest.fixture(scope="module")
def real() -> FileCalendar:
    return load_calendar(ROOT / "config" / "calendars")


def in_2027(month: int, day: int) -> datetime:
    return datetime(2027, month, day, 10, tzinfo=EXCHANGE_TZ)


@pytest.mark.parametrize("exchange", ["NSE", "BSE"])
def test_2027_holidays_and_trading_day_count(real: FileCalendar, exchange: str) -> None:
    days = real.trading_days(exchange, date(2027, 1, 1), date(2027, 12, 31))
    year = (date(2027, 1, 1) + timedelta(days=i) for i in range(365))
    assert {day for day in year if day.weekday() < 5 and day not in days} == CLOSED_WEEKDAYS_2027
    assert len(CLOSED_WEEKDAYS_2027) == 10
    assert len(days) == 251  # no weekend session, and Muhurat is left out until announced


def test_2027_weekly_expiries_move_off_holidays(real: FileCalendar) -> None:
    assert real.next_expiry("NIFTY", "weekly_nearest", in_2027(1, 20)) == date(2027, 1, 25)
    assert real.next_expiry("SENSEX", "weekly_nearest", in_2027(4, 9)) == date(2027, 4, 13)


@pytest.mark.parametrize("underlying", ["NIFTY", "SENSEX"])
def test_2027_monthly_expiries(real: FileCalendar, underlying: str) -> None:
    found: list[str] = []
    ts = in_2027(1, 1)
    for _ in range(12):
        expiry = real.next_expiry(underlying, "monthly_nearest", ts)
        found.append(expiry.isoformat())
        ts = datetime.combine(expiry + timedelta(days=1), time(), EXCHANGE_TZ)
    assert found == MONTHLY_2027[underlying]


def test_the_files_say_what_the_owner_has_checked(real: FileCalendar) -> None:
    status = {item.subject: item.status for item in real.provenance}
    assert status == {
        "NSE": (
            "2027 checked by owner 2026-12-30; 2021-2026 sessions checked against 1-minute "
            "index history 2027-01-01"
        ),
        "NIFTY": "2027 checked by owner 2026-12-30; 2021-2026 not checked",
        "BSE": (
            "2021-2026 sessions checked against SENSEX 1-minute history 2027-01-02; holidays "
            "copied from NSE; not checked against BSE notices"
        ),
        "SENSEX": "draft_awaiting_owner_check",
    }
    notes = {item.subject: " ".join(item.notes) for item in real.provenance}
    assert "owner chose" in notes["NSE"]
    assert "owner chose" in notes["BSE"]
    assert "COPIED FROM NSE" in notes["BSE"]
    for day in ("2021-11-04", "2022-10-24", "2023-11-12"):
        assert day in notes["NSE"]
    assert "derived from candles, circular not yet checked" in notes["NSE"]
    assert "known issue: 2022-08-09" in notes["BSE"]
    assert "derived from candles, circular not yet checked" in notes["BSE"]
    assert all(item.sources for item in real.provenance)


@pytest.mark.parametrize(
    ("year", "count"),
    [(2021, 248), (2022, 248), (2023, 246), (2024, 249), (2025, 249), (2026, 247), (2027, 251)],
)
@pytest.mark.parametrize("exchange", ["NSE", "BSE"])
def test_trading_days_per_year(
    real: FileCalendar, exchange: str, year: int, count: int
) -> None:
    days = real.trading_days(exchange, date(year, 1, 1), date(year, 12, 31))
    assert len(days) == count


@pytest.mark.parametrize("exchange", ["NSE", "BSE"])
def test_22_january_2024_is_a_holiday(real: FileCalendar, exchange: str) -> None:
    assert real.session(exchange, date(2024, 1, 22)) is None


TWO = "09:15-10:00 11:30-12:30"
SPECIAL_SESSIONS = [
    (date(2021, 11, 4), "muhurat", "18:15-19:15"),
    (date(2022, 10, 24), "muhurat", "18:15-19:15"),
    (date(2023, 11, 12), "muhurat", "18:15-19:15"),
    (date(2024, 1, 20), "regular", "09:15-15:30"),
    (date(2024, 3, 2), "dr_drill", TWO),
    (date(2024, 5, 18), "dr_drill", TWO),
    (date(2024, 11, 1), "muhurat", "18:00-19:00"),
    (date(2025, 2, 1), "regular", "09:15-15:30"),
    (date(2025, 10, 21), "muhurat", "13:45-14:45"),
    (date(2026, 2, 1), "regular", "09:15-15:30"),
    (date(2026, 11, 8), "muhurat", "14:20-15:30"),
]


@pytest.mark.parametrize("exchange", ["NSE", "BSE"])
@pytest.mark.parametrize(("day", "kind", "hours"), SPECIAL_SESSIONS)
def test_the_special_sessions(
    real: FileCalendar, exchange: str, day: date, kind: str, hours: str
) -> None:
    session = real.session(exchange, day)
    assert session is not None
    assert session.kind == kind
    assert " ".join(f"{a:%H:%M}-{b:%H:%M}" for a, b in session.windows) == hours


def test_the_2025_saturday_budget_session(real: FileCalendar) -> None:
    assert date(2025, 2, 1).weekday() == 5
    assert real.session("NSE", date(2025, 2, 1)) is not None


@pytest.mark.parametrize("exchange", ["NSE", "BSE"])
def test_the_day_before_the_2027_files_began_has_a_session(
    real: FileCalendar, exchange: str
) -> None:
    assert real.session(exchange, date(2026, 12, 30)) is not None


@pytest.mark.parametrize(
    "day", [date(2023, 6, 29), date(2024, 5, 20), date(2024, 11, 20), date(2026, 1, 15)]
)
def test_holidays_added_by_later_circulars(real: FileCalendar, day: date) -> None:
    assert real.session("NSE", day) is None


@pytest.mark.parametrize(
    ("today", "expiry"),
    [
        (date(2021, 3, 8), date(2021, 3, 10)),  # Thursday is a holiday
        (date(2023, 6, 26), date(2023, 6, 28)),  # Thursday is a holiday
        (date(2025, 8, 25), date(2025, 8, 28)),  # the last Thursday expiry
        (date(2025, 9, 1), date(2025, 9, 2)),  # the first Tuesday expiry
        (date(2026, 1, 12), date(2026, 1, 13)),
    ],
)
def test_nifty_weekly_expiries_across_the_years(
    real: FileCalendar, today: date, expiry: date
) -> None:
    ts = datetime.combine(today, time(10), EXCHANGE_TZ)
    assert real.next_expiry("NIFTY", "weekly_nearest", ts) == expiry


def test_provenance_says_what_each_sessions_file_covers(cal: FileCalendar) -> None:
    covers = {item.file: (item.covers_from, item.covers_to) for item in cal.provenance}
    whole_year = (d(1, 1), d(12, 31))
    assert covers["FAKE_sessions_NSE.yaml"] == whole_year
    assert covers["FAKE_sessions_BSE.yaml"] == whole_year
    assert covers["FAKE_expiry_FAKEIDX.yaml"] == (None, None)
