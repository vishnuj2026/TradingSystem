"""Checks on the instrument list against the calendar (card P1-4).

Nothing here changes a record: a disagreement is reported and the master's date is used
(decisions 11 and 30). What cannot be checked is counted and said, never taken as correct.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from trading.core.calendar import CalendarError, FileCalendar
from trading.core.clock import EXCHANGE_TZ
from trading.core.models import InstrumentRecord

# The calendar whose trading days apply to a derivative's exchange.
CALENDAR_EXCHANGE = {"NFO": "NSE", "BFO": "BSE"}
# The dates of the calendar data that has been checked (decision 31 and
# config/calendars/README.md): 2027 by the owner against the circulars, the NSE sessions of 2021
# to 2026 against 1-minute index history (decision 73), the BSE sessions of 2021 to 2026 against
# 1-minute SENSEX history (decisions 78 and 82). Extend these when more is checked.
VERIFIED_SESSIONS = {
    "NSE": (date(2021, 1, 1), date(2027, 12, 31)),
    "BSE": (date(2021, 1, 1), date(2026, 12, 31)),
}
VERIFIED_RULES = {"NIFTY": (date(2027, 1, 1), date(2027, 12, 31))}
SHOWN = 5  # flagged expiries named in a report line


@dataclass(frozen=True, slots=True, order=True)
class Flagged:
    exchange: str
    underlying: str
    expiry: date


@dataclass(frozen=True, slots=True)
class ExpiryReport:
    expiries: int  # distinct (exchange, underlying, expiry), today or later
    rule_mismatches: tuple[Flagged, ...]
    not_trading_days: tuple[Flagged, ...]
    no_rule: int  # only the trading day was checked
    not_covered: int  # nothing was checked
    unverified: int  # compared with data that the owner has not checked

    @property
    def flagged(self) -> int:
        return len(self.rule_mismatches) + len(self.not_trading_days)

    def lines(self) -> list[str]:
        lines = [
            f"expiry check: {self.expiries} expiries; {len(self.rule_mismatches)} off the "
            f"calendar rule, {len(self.not_trading_days)} not on a trading day "
            "(the master's dates are kept)",
            f"not checked: {self.not_covered} outside the calendar; {self.no_rule} with no "
            f"expiry rule (trading day only); {self.unverified} compared with calendar data "
            "the owner has not verified",
        ]
        for title, found in (
            ("off the rule", self.rule_mismatches),
            ("not a trading day", self.not_trading_days),
        ):
            if found:
                named = ", ".join(
                    f"{f.exchange} {f.underlying} {f.expiry}" for f in found[:SHOWN]
                )
                more = f" and {len(found) - SHOWN} more" if len(found) > SHOWN else ""
                lines.append(f"{title}: {named}{more}")
        return lines


def check_expiries(
    records: Sequence[InstrumentRecord], calendar: FileCalendar, now: datetime
) -> ExpiryReport:
    """Each current expiry must be a trading day of its exchange and, where the underlying has a
    rule, a date of that rule."""
    today = now.astimezone(EXCHANGE_TZ).date()
    midnight = datetime.combine(today, time.min, EXCHANGE_TZ)  # today's expiry still counts
    ruled = {f.subject for f in calendar.provenance if f.covers_from is None}
    expiries = sorted(
        {
            Flagged(r.exchange, r.underlying, r.expiry)
            for r in records
            if r.underlying is not None and r.expiry is not None and r.expiry >= today
        }
    )
    mismatches: list[Flagged] = []
    closed: list[Flagged] = []
    no_rule = not_covered = unverified = 0
    for found in expiries:
        exchange = CALENDAR_EXCHANGE.get(found.exchange)
        try:
            if exchange is None:
                raise CalendarError("no calendar for this exchange")
            session = calendar.session(exchange, found.expiry)
        except CalendarError:
            not_covered += 1
            continue
        verified = _within(VERIFIED_SESSIONS.get(exchange), found.expiry)
        if session is None:
            closed.append(found)
        elif found.underlying not in ruled:
            no_rule += 1
        else:
            verified = verified and _within(VERIFIED_RULES.get(found.underlying), found.expiry)
            try:
                calendar.next_expiry(found.underlying, found.expiry, midnight)
            except CalendarError:
                mismatches.append(found)
        unverified += not verified
    return ExpiryReport(
        len(expiries), tuple(mismatches), tuple(closed), no_rule, not_covered, unverified
    )


def skipped_days(calendar: FileCalendar, previous: datetime, now: datetime) -> tuple[date, ...]:
    """Trading days strictly between the previous snapshot's date and today (IST): days without
    a list of their own. A trading day has a session on any exchange of the calendar. Raises
    CalendarError if the calendar does not cover one of the days."""
    exchanges = [f.subject for f in calendar.provenance if f.covers_from is not None]
    if not exchanges:
        raise CalendarError("there is no sessions file in the calendar")
    today = now.astimezone(EXCHANGE_TZ).date()
    day = previous.astimezone(EXCHANGE_TZ).date() + timedelta(days=1)
    found: list[date] = []
    while day < today:
        if any([calendar.session(exchange, day) for exchange in exchanges]):
            found.append(day)
        day += timedelta(days=1)
    return tuple(found)


def skipped_line(previous: datetime, days: Sequence[date]) -> str:
    since = previous.astimezone(EXCHANGE_TZ).date()
    start = f"skipped trading days since the last snapshot ({since}): "
    if not days:
        return start + "none"
    more = f" and {len(days) - SHOWN} more" if len(days) > SHOWN else ""
    line = f"{start}{len(days)} ({', '.join(str(d) for d in days[:SHOWN])}{more})"
    spans = VERIFIED_SESSIONS.values()
    if any(not any(_within(span, d) for span in spans) for d in days):
        line += " (calendar not verified for these days)"
    return line


def _within(span: tuple[date, date] | None, day: date) -> bool:
    return span is not None and span[0] <= day <= span[1]
