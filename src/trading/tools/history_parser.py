"""Parses and checks the saved index history (card P2-6, step B without the store).

    python -m trading.tools.history_parser

Offline. Reads data/history/zerodha/minute/ and config/calendars/, and writes nothing. Prints
counts and dates, never a price or the content of a file. Writing to the store waits for P2-4.

A candle is stamped with the start of its minute (decision 67). This is the one place where it
becomes a BarEvent, which is stamped with its end, through `bar_end`.

A day with anything wrong is refused as a whole. Missing minutes are counted and reported. The run
fails if a day is refused, a calendar session has no candle, something cannot be read or an index
has no file.

For days the calendar does not cover, the regular hours 09:15 to 15:30 are assumed.
"""

from __future__ import annotations

import contextlib
import json
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from trading.core.calendar import CalendarError, FileCalendar, Provenance, load_calendar
from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent
from trading.core.models import TradingSession
from trading.core.types import InstrumentId, Timeframe
from trading.hub.bar_builder import bar_end
from trading.sessions.zerodha import BROKER
from trading.tools.import_history import (
    HISTORY_DIR,
    INDICES,
    BadArguments,
    Index,
    saved_ranges,
)

REPOSITORY = Path(__file__).resolve().parents[3]
REGULAR_OPEN, REGULAR_CLOSE = time(9, 15), time(15, 30)
_ONE_MINUTE = Timeframe("1m")
_MINUTE = timedelta(minutes=1)
_DAY = timedelta(days=1)

NO_FIT = "a value that does not fit"
UNORDERED = "timestamps out of order or duplicated"
OFF_MINUTE = "a timestamp not on a whole minute"
OUTSIDE = "outside the session"
NOT_POSITIVE = "a price that is not positive"
HIGH_LOW = "high or low does not contain open and close"
NO_SESSION = "no session on that day in the calendar"


@dataclass(frozen=True, slots=True)
class DayCandles:
    day: date
    candles: int  # as saved, whether or not the day is accepted
    bars: tuple[BarEvent, ...]  # empty if refused, or if bars are not kept
    refused: frozenset[str]  # the reasons
    missing_minutes: int = 0  # of an accepted day


@dataclass(slots=True)
class IndexHistory:
    files: int = 0
    unreadable_files: int = 0
    unexpected_files: int = 0
    unplaced_candles: int = 0  # outside the range of their file, or with no readable date
    overlaps: list[str] = field(default_factory=list)
    covered_to: date | None = None  # the newest day any file was asked for
    days: list[DayCandles] = field(default_factory=list)  # in date order


def _covers(calendar: FileCalendar, exchange: str) -> tuple[Provenance, date, date]:
    for item in calendar.provenance:
        if item.subject == exchange and item.covers_from and item.covers_to:
            return item, item.covers_from, item.covers_to
    raise CalendarError(f"no calendar for exchange '{exchange}'")


def _session(calendar: FileCalendar, exchange: str, day: date) -> TradingSession | None:
    _, first, last = _covers(calendar, exchange)
    if first <= day <= last:
        return calendar.session(exchange, day)
    return TradingSession(
        exchange,
        day,
        datetime.combine(day, REGULAR_OPEN, EXCHANGE_TZ),
        datetime.combine(day, REGULAR_CLOSE, EXCHANGE_TZ),
    )


def _day_of(row: object) -> date | None:
    if isinstance(row, list) and row and isinstance(row[0], str):
        with contextlib.suppress(ValueError):
            return date.fromisoformat(row[0][:10])
    return None


def _price(value: object) -> Decimal | None:
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    return Decimal(value) if type(value) is int else None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _stamp(value: object) -> datetime | None:
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").astimezone(EXCHANGE_TZ)
    return None


def _day(
    day: date,
    rows: Sequence[Any],
    index: Index,
    session: TradingSession | None,
) -> DayCandles:
    """Validate one day's rows and, if all are good, make its bars."""
    reasons: set[str] = set() if session else {NO_SESSION}
    bars: list[BarEvent] = []
    previous: datetime | None = None
    for row in rows:
        if len(row) not in (6, 7):
            reasons.add(NO_FIT)
            continue
        start = _stamp(row[0])
        prices = [_price(value) for value in row[1:5]]
        volume = _count(row[5])
        interest = _count(row[6]) if len(row) == 7 else None
        if start is None or volume is None or (len(row) == 7 and interest is None):
            reasons.add(NO_FIT)
            continue
        if previous is not None and start <= previous:
            reasons.add(UNORDERED)
        previous = start
        if start.second or start.microsecond:
            reasons.add(OFF_MINUTE)
        if session and not session.open <= start < session.close:
            reasons.add(OUTSIDE)
        open_, high, low, close = prices
        if open_ is None or high is None or low is None or close is None:
            reasons.add(NO_FIT)
            continue
        if min(open_, high, low, close) <= 0:
            reasons.add(NOT_POSITIVE)
        if high < max(open_, low, close) or low > min(open_, high, close):
            reasons.add(HIGH_LOW)
        if reasons or session is None:
            continue
        end = bar_end(start, _ONE_MINUTE, session)
        bars.append(
            BarEvent(
                ts=end,
                instrument_id=InstrumentId(index.instrument_id),
                timeframe=_ONE_MINUTE,
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=volume,
                start_ts=start,
                end_ts=end,
                open_interest=interest,
                source=BROKER,
                is_backfill=True,
            )
        )
    if reasons or session is None:
        return DayCandles(day, len(rows), (), frozenset(reasons))
    missing = (session.close - session.open) // _MINUTE - len(bars)
    return DayCandles(day, len(rows), tuple(bars), frozenset(), missing)


def _rows(path: Path) -> list[Any] | None:
    with contextlib.suppress(ValueError, KeyError, TypeError):  # their text could quote the data
        body = json.loads(path.read_bytes(), parse_float=Decimal, parse_constant=lambda _: None)
        rows = body["data"]["candles"]
        if isinstance(rows, list):
            return rows
    return None


def read_index(
    folder: Path, index: Index, calendar: FileCalendar, *, keep_bars: bool = True
) -> IndexHistory:
    """The saved files of one index, oldest first. A day's rows are held until no later file
    can have any, so that memory does not grow with the history."""
    history = IndexHistory()
    saved = saved_ranges(folder)
    history.files = len(saved)
    history.unexpected_files = len(list(folder.glob("*.unexpected")))
    pending: dict[date, list[Any]] = {}
    widest: tuple[date, str] | None = None
    for position, (start, end, path) in enumerate(saved):
        if widest and start <= widest[0]:
            history.overlaps.append(f"{widest[1]} and {path.stem}")
        if widest is None or end > widest[0]:
            widest = (end, path.stem)
        rows = _rows(path)
        if rows is None:
            history.unreadable_files += 1
            rows = []
        for row in rows:
            day = _day_of(row)
            if day is None or not start <= day <= end:
                history.unplaced_candles += 1
            else:
                pending.setdefault(day, []).append(row)
        following = saved[position + 1][0] if position + 1 < len(saved) else date.max
        for day in sorted(d for d in pending if d < following):
            result = _day(day, pending.pop(day), index, _session(calendar, index.exchange, day))
            if not keep_bars:
                result = DayCandles(
                    day, result.candles, (), result.refused, result.missing_minutes
                )
            history.days.append(result)
    history.covered_to = widest[0] if widest else None
    return history


# --- The report -------------------------------------------------------------------------


def _dates(days: Sequence[date]) -> str:
    return f"{len(days)}: {' '.join(map(str, days))}" if days else "0"


def _between(first: date, last: date) -> list[date]:
    return [first + n * _DAY for n in range((last - first).days + 1)]


def _report(
    history: IndexHistory, index: Index, calendar: FileCalendar, show: Callable[[str], None]
) -> bool:
    """False if the run should fail."""

    def say(text: str) -> None:
        show(f"{index.name}: {text}")

    if not history.days or history.covered_to is None:
        say("no candles" if history.files else "no files")
        return False
    days = history.days
    with_candles = {d.day for d in days}
    first, last = days[0].day, days[-1].day
    accepted = [d for d in days if not d.refused]
    refused = [d for d in days if d.refused]

    say(f"files: {history.files}")
    say(
        f"days with candles: {len(days)}, candles: {sum(d.candles for d in days)}, "
        f"{first} to {last}"
    )
    say(f"days accepted: {len(accepted)}, candles: {sum(d.candles for d in accepted)}")
    say(f"days refused: {len(refused)}")
    reasons = Counter(reason for d in refused for reason in d.refused)
    for reason in sorted(reasons):
        say(f"refused, {reason}: {_dates([d.day for d in refused if reason in d.refused])}")
    without = [d for d in _between(first, last) if d.weekday() < 5 and d not in with_candles]
    say(f"weekdays without candles between the first and last day: {len(without)}")

    gaps = [d.missing_minutes for d in accepted]
    text = (
        f"missing minutes on accepted days: {sum(gaps)} in all; "
        f"days complete: {sum(g == 0 for g in gaps)}, "
        f"1 to 5 missing: {sum(1 <= g <= 5 for g in gaps)}, "
        f"6 to 30: {sum(6 <= g <= 30 for g in gaps)}, "
        f"31 to 120: {sum(31 <= g <= 120 for g in gaps)}, "
        f"over 120: {sum(g > 120 for g in gaps)}"
    )
    if any(gaps):
        worst = max(accepted, key=lambda d: d.missing_minutes)
        text += f"; most: {worst.missing_minutes} on {worst.day}"
    say(text)

    say(f"overlapping or duplicate ranges between saved files: {len(history.overlaps)}")
    for pair in history.overlaps:
        say(f"overlap: {pair}")
    if history.unreadable_files or history.unplaced_candles or history.unexpected_files:
        say(
            f"files not understood: {history.unreadable_files}, candles outside their file's "
            f"range or without a date: {history.unplaced_candles}, .unexpected files: "
            f"{history.unexpected_files}"
        )

    source, start, stop = _covers(calendar, index.exchange)
    say(f"calendar: {index.exchange}, status: {source.status or 'not given'}")
    closed = [
        d
        for d in sorted(with_candles)
        if start <= d <= stop and calendar.session(index.exchange, d) is None
    ]
    say(f"from {start}, days with candles that the calendar calls non-trading: {_dates(closed)}")
    low, high = max(start, first), min(stop, history.covered_to)
    sessions = calendar.trading_days(index.exchange, low, high) if low <= high else ()
    absent = [d for d in sessions if d not in with_candles]
    say(f"from {start}, calendar sessions with no candles: {_dates(absent)}")
    old = f"before {start} (calendar not available)"
    say(f"{old}, weekdays without candles: {_dates([d for d in without if d < start])}")
    weekends = [d for d in sorted(with_candles) if d < start and d.weekday() >= 5]
    say(f"{old}, weekend days with candles: {_dates(weekends)}")

    return not (refused or absent or history.unreadable_files or history.unplaced_candles)


def run(argv: Sequence[str], *, root: Path, show: Callable[[str], None]) -> int:
    try:
        if argv:
            raise BadArguments("this command takes no argument")
        calendar = load_calendar(root / "config" / "calendars")
        code = 0
        for index in INDICES:
            folder = root / HISTORY_DIR / "minute" / index.name
            history = read_index(folder, index, calendar, keep_bars=False)
            if not _report(history, index, calendar, show):
                code = 1
    except Exception as error:  # the type only: a message could quote the data
        show(f"error: {type(error).__name__}")
        return 1
    return code


def main() -> int:
    return run(sys.argv[1:], root=REPOSITORY, show=print)


if __name__ == "__main__":
    sys.exit(main())
