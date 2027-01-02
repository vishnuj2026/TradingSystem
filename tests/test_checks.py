"""Checks on the instrument list against the calendar (card P1-4). All data is FAKE."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from trading.core.calendar import CalendarError, FileCalendar, load_calendar
from trading.core.clock import EXCHANGE_TZ
from trading.core.models import InstrumentRecord
from trading.core.types import InstrumentKind, future_id
from trading.instruments import checks

FAKE_CALENDARS = Path(__file__).resolve().parent / "fixtures" / "calendars"
# A Monday. 4 and 5 March 2031 are FAKE NSE holidays, so that week's Wednesday expiry moves here.
NOW = datetime(2031, 3, 3, 18, 0, tzinfo=EXCHANGE_TZ)
YEAR = (date(2031, 1, 1), date(2031, 12, 31))


@pytest.fixture(scope="module")
def calendar() -> FileCalendar:
    return load_calendar(FAKE_CALENDARS, allow_fake=True)


def contract(underlying: str, expiry: date, exchange: str = "NFO") -> InstrumentRecord:
    return InstrumentRecord(
        instrument_id=future_id(exchange, underlying, expiry),
        kind=InstrumentKind.FUT,
        exchange=exchange,
        underlying=underlying,
        expiry=expiry,
        strike=None,
        opt_type=None,
        isin=None,
        lot_size=10,
        tick_size=Decimal("0.05"),
        valid_from=NOW.date(),
        valid_to=None,
        brokers=(),
    )


def day(month: int, number: int) -> date:
    return date(2031, month, number)


def test_expiries_that_follow_the_rule_are_not_flagged(calendar: FileCalendar) -> None:
    records = [
        contract("FAKEIDX", day(3, 3)),  # today, after the close, moved by two holidays
        contract("FAKEIDX", day(3, 12)),
        contract("FAKEIDX", day(7, 4)),  # the rule changes to Friday in July
        contract("FAKEBSE", day(3, 10), "BFO"),
    ]
    report = checks.check_expiries(records, calendar, NOW)
    assert report.expiries == 4
    assert report.rule_mismatches == ()
    assert report.not_trading_days == ()
    assert (report.no_rule, report.not_covered) == (0, 0)


def test_an_expiry_off_the_rule_is_flagged_and_left_as_it_is(calendar: FileCalendar) -> None:
    record = contract("FAKEIDX", day(3, 13))  # a Thursday
    report = checks.check_expiries([record], calendar, NOW)
    assert report.rule_mismatches == (checks.Flagged("NFO", "FAKEIDX", day(3, 13)),)
    assert record.expiry == day(3, 13)


@pytest.mark.parametrize("expiry", [day(3, 8), day(3, 5)])  # a Saturday, a holiday
def test_an_expiry_on_a_non_trading_day_is_flagged(calendar: FileCalendar, expiry: date) -> None:
    for underlying in ("FAKEIDX", "MADEUPCO"):  # with and without a rule
        report = checks.check_expiries([contract(underlying, expiry)], calendar, NOW)
        assert report.not_trading_days == (checks.Flagged("NFO", underlying, expiry),)
        assert report.rule_mismatches == ()


def test_an_underlying_with_no_rule_is_counted(calendar: FileCalendar) -> None:
    report = checks.check_expiries([contract("MADEUPCO", day(3, 27))], calendar, NOW)
    assert (report.expiries, report.no_rule, report.not_covered) == (1, 1, 0)
    assert report.rule_mismatches == ()


@pytest.mark.parametrize(
    "record",
    [
        contract("FAKEIDX", date(2032, 3, 3)),  # after the data ends
        contract("FAKEIDX", day(3, 12), "XYZ"),  # no calendar for this exchange
    ],
)
def test_what_the_calendar_does_not_cover_is_counted_as_not_checked(
    calendar: FileCalendar, record: InstrumentRecord
) -> None:
    report = checks.check_expiries([record], calendar, NOW)
    assert (report.expiries, report.not_covered, report.no_rule) == (1, 1, 0)
    assert report.rule_mismatches == report.not_trading_days == ()


def test_past_expiries_and_repeats_are_not_counted(calendar: FileCalendar) -> None:
    records = [
        contract("FAKEIDX", day(2, 26)),
        contract("FAKEIDX", day(3, 12)),
        contract("FAKEIDX", day(3, 12)),
    ]
    assert checks.check_expiries(records, calendar, NOW).expiries == 1


def test_what_of_the_calendar_is_verified() -> None:
    year = (date(2027, 1, 1), date(2027, 12, 31))
    assert {
        "NSE": (date(2021, 1, 1), date(2027, 12, 31)),
        "BSE": (date(2021, 1, 1), date(2026, 12, 31)),  # not 2027
    } == checks.VERIFIED_SESSIONS
    assert {"NIFTY": year} == checks.VERIFIED_RULES


@pytest.mark.parametrize(
    ("expiry", "unverified"), [(date(2026, 3, 12), 0), (date(2027, 3, 11), 1)]
)
def test_bse_sessions_are_verified_to_2026(expiry: date, unverified: int) -> None:
    real = load_calendar(Path(__file__).resolve().parents[1] / "config" / "calendars")
    now = datetime(2026, 3, 2, 18, 0, tzinfo=EXCHANGE_TZ)
    report = checks.check_expiries([contract("MADEUPCO", expiry, "BFO")], real, now)
    assert (report.no_rule, report.unverified) == (1, unverified)


def test_comparisons_with_unverified_data_are_counted(
    calendar: FileCalendar, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = [
        contract("FAKEIDX", day(3, 12)),  # sessions and rule
        contract("MADEUPCO", day(3, 27)),  # sessions only
        contract("FAKEBSE", day(3, 10), "BFO"),
        contract("FAKEIDX", date(2032, 3, 3)),  # not compared at all
    ]
    assert checks.check_expiries(records, calendar, NOW).unverified == 3
    monkeypatch.setattr(checks, "VERIFIED_SESSIONS", {"NSE": YEAR})
    monkeypatch.setattr(checks, "VERIFIED_RULES", {"FAKEIDX": YEAR})
    assert checks.check_expiries(records, calendar, NOW).unverified == 1  # the BSE one


def test_the_report_says_what_was_and_was_not_checked(calendar: FileCalendar) -> None:
    records = [
        contract("FAKEIDX", day(3, 13)),
        contract("MADEUPCO", day(3, 8)),
        contract("MADEUPCO", day(3, 27)),
        contract("FAKEIDX", date(2032, 3, 3)),
    ]
    assert checks.check_expiries(records, calendar, NOW).lines() == [
        "expiry check: 4 expiries; 1 off the calendar rule, 1 not on a trading day "
        "(the master's dates are kept)",
        "not checked: 1 outside the calendar; 1 with no expiry rule (trading day only); "
        "3 compared with calendar data the owner has not verified",
        "off the rule: NFO FAKEIDX 2031-03-13",
        "not a trading day: NFO MADEUPCO 2031-03-08",
    ]


def test_long_lists_are_cut(calendar: FileCalendar) -> None:
    records = [contract(f"MADEUP{i}", day(3, 8)) for i in range(8)]
    last = checks.check_expiries(records, calendar, NOW).lines()[-1]
    assert last.count("2031-03-08") == checks.SHOWN == 5
    assert last.endswith("and 3 more")


# --- Skipped trading days ---------------------------------------------------------------


def at(month: int, number: int, hour: int = 9) -> datetime:
    return datetime(2031, month, number, hour, tzinfo=EXCHANGE_TZ)


@pytest.mark.parametrize(
    ("previous", "now", "skipped"),
    [
        (at(3, 3), at(3, 3, 18), ()),
        (at(3, 6), at(3, 7), ()),
        (at(3, 7), at(3, 10), ()),  # a weekend
        # 4 and 5 March are FAKE NSE holidays only: a day open on any exchange counts
        (at(3, 3), at(3, 7), (day(3, 4), day(3, 5), day(3, 6))),
        (at(2, 14), at(2, 18), (day(2, 16), day(2, 17))),  # 16 February: a FAKE Sunday session
        # 20:00 UTC on the 5th is the 6th in India
        (datetime(2031, 3, 5, 20, tzinfo=UTC), at(3, 10), (day(3, 7),)),
    ],
)
def test_skipped_days_are_the_trading_days_in_between(
    calendar: FileCalendar, previous: datetime, now: datetime, skipped: tuple[date, ...]
) -> None:
    assert checks.skipped_days(calendar, previous, now) == skipped


def test_days_the_calendar_does_not_cover_are_an_error(calendar: FileCalendar) -> None:
    with pytest.raises(CalendarError):
        checks.skipped_days(calendar, datetime(2030, 12, 20, tzinfo=EXCHANGE_TZ), at(1, 3))


def test_the_skipped_day_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "VERIFIED_SESSIONS", {"NSE": YEAR})
    since = "skipped trading days since the last snapshot (2031-03-03): "
    assert checks.skipped_line(at(3, 3), ()) == since + "none"
    assert checks.skipped_line(at(3, 3), (day(3, 6), day(3, 7))) == (
        since + "2 (2031-03-06, 2031-03-07)"
    )
    many = tuple(day(4, n) for n in range(1, 9))
    line = checks.skipped_line(at(3, 3), many)
    assert line.startswith(since + "8 (2031-04-01, ")
    assert line.endswith("2031-04-05 and 3 more)")


@pytest.mark.parametrize(
    ("days", "noted"),
    [
        ((), False),
        ((day(3, 6), day(3, 7)), False),
        ((day(3, 7), day(3, 10)), True),  # one day outside is enough
        (tuple(day(3, n) for n in (3, 6, 7, 10, 11, 12)), True),
        ((*(day(3, n) for n in (3, 4, 5, 6, 7)), day(3, 10)), True),  # also one not named
    ],
)
def test_skipped_days_outside_the_verified_range_are_noted(
    monkeypatch: pytest.MonkeyPatch, days: tuple[date, ...], noted: bool
) -> None:
    monkeypatch.setattr(checks, "VERIFIED_SESSIONS", {"NSE": (day(3, 1), day(3, 7))})
    line = checks.skipped_line(at(3, 2), days)
    assert line.endswith(" (calendar not verified for these days)") == noted
