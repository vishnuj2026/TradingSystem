"""Audit the owner's historical option data (card A-1), offline and read-only.

The zips are read member by member, never extracted, and nothing is written next to them or
imported. The output holds counts, dates, times, strikes and ratios only: never a price, and never
a line of a file.

    python -m trading.tools.audit_options --tables <file for the per-expiry table>
"""

from __future__ import annotations

import argparse
import csv
import io
import math
import re
import sys
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from statistics import median

from trading.core.calendar import CalendarError, FileCalendar, load_calendar
from trading.core.clock import EXCHANGE_TZ
from trading.core.types import BarDataset, InstrumentId, Timeframe
from trading.storage.parquet import ParquetMarketDataStore

REPOSITORY = Path(__file__).resolve().parents[3]

SPOT_MEMBER = "nifty_spot.csv"
COLUMNS = ("Date", "Timestamp", "Open", "High", "Low", "Close", "Volume", "OI", "Ticker")
LOTS = (25, 50, 65, 75)
SHIFTS = (-1, 0, 1)
_NIFTY = InstrumentId("NSE:NIFTY50")
_MEMBER = re.compile(r"^(\d+(?:\.\d+)?)(CE|PE)_(\d{8})\.csv$")
_TICKER = re.compile(r"^NIFTY(\d{2})([A-Z]{3})(\d{2})(CE|PE|C|P)(\d+(?:\.\d+)?)$")
_STAMP = re.compile(r"^\d\d-\d\d-\d{4} \d\d:\d\d:\d\d$")
_MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
_REGULAR = frozenset(range(9 * 60 + 15, 15 * 60 + 30))  # used where the calendar has no year
_NEAR = Decimal("0.01")
_FAR = Decimal("0.05")
_PARITY_BAND = Decimal("0.03")
BUCKETS = ("d0_6", "d7_13", "d14_20", "d21_up")  # calendar days to expiry

Candle = tuple[Decimal, Decimal, Decimal, Decimal]  # open, high, low, close
History = Callable[[date], Mapping[int, Candle]]  # by the minute of the day the candle starts


def stored_minutes(store: ParquetMarketDataStore) -> History:
    """The stored NIFTY50 1-minute candles of one day, by starting minute."""

    @lru_cache(maxsize=128)
    def read(day: date) -> Mapping[int, Candle]:
        found = {}
        for stored in store.read_bars(BarDataset.BROKER_HISTORY, day, {_NIFTY}, Timeframe("1m")):
            bar = stored.bar
            start = bar.start_ts.astimezone(EXCHANGE_TZ)
            found[start.hour * 60 + start.minute] = (bar.open, bar.high, bar.low, bar.close)
        return found

    return read


@dataclass
class Parity:
    """Residual (call - put + strike - spot) / spot, with the spot taken at T + shift minutes."""

    samples: int
    median: dict[int, float]
    p95: dict[int, float]  # of the absolute residual
    fit: dict[int, float]  # median distance from the day's own median: carry removed
    best_shift: int
    call_ratio: float  # at-the-money call / spot


@dataclass
class Audit:
    expiry: date
    counts: Counter[str] = field(default_factory=Counter)
    headers: Counter[str] = field(default_factory=Counter)
    tickers: Counter[str] = field(default_factory=Counter)
    strikes: tuple[Decimal, ...] = ()
    spacing: Counter[Decimal] = field(default_factory=Counter)
    option_days: set[date] = field(default_factory=set)
    spot_days: set[date] = field(default_factory=set)
    volume_gcd: int = 0
    oi_gcd: int = 0
    oi_gaps: Counter[int] = field(default_factory=Counter)
    bars_per_day: Counter[int] = field(default_factory=Counter)  # spot file
    first_minute: Counter[int] = field(default_factory=Counter)  # spot file
    last_minute: Counter[int] = field(default_factory=Counter)  # spot file
    pre_open: Counter[int] = field(default_factory=Counter)  # spot file
    off_minutes: Counter[int] = field(default_factory=Counter)  # option rows outside the session
    other_names: Counter[str] = field(default_factory=Counter)  # members that are not expected
    option_first_minute: Counter[int] = field(default_factory=Counter)  # any option file
    option_last_minute: Counter[int] = field(default_factory=Counter)
    window: tuple[float, float, float, float] | None = None  # low/high strike vs spot, both ends
    band: tuple[float, float] | None = None  # the same for a typical day: median over the days
    spot_error: dict[str, float] = field(default_factory=dict)
    spot_scale: float | None = None
    members: dict[str, tuple[int, int]] = field(default_factory=dict)  # option file -> crc, size
    parity: Parity | None = None


@dataclass
class _File:
    strike: Decimal
    side: str
    minutes: dict[date, int] = field(default_factory=dict)  # session minutes present
    closes: dict[date, dict[int, Decimal]] = field(default_factory=dict)  # traded, near money


class _Zip:
    """The state of one expiry while its members are read."""

    def __init__(self, expiry: date, history: History, calendar: FileCalendar) -> None:
        self.out = Audit(expiry)
        self.history = history
        self.calendar = calendar
        self.sessions: dict[date, frozenset[int] | None] = {}
        self.refs: dict[date, Decimal | None] = {}
        self.spot_values: dict[date, list[Decimal]] = {}
        self.option_minutes: dict[date, set[int]] = {}
        self.files: list[_File] = []
        self.days: dict[str, date | None] = {}
        self.prices: dict[str, Decimal] = {}
        self.errors: dict[str, list[float]] = {}
        self.scales: list[float] = []

    def session(self, day: date) -> frozenset[int] | None:
        """The minutes that trade on a day, or None for a day with no session."""
        if day not in self.sessions:
            try:
                found = self.calendar.session("NSE", day)
            except CalendarError:
                self.sessions[day] = _REGULAR if self.history(day) else None
            else:
                self.sessions[day] = None if found is None else frozenset(
                    minute
                    for start, end in found.windows
                    for minute in range(start.hour * 60 + start.minute, end.hour * 60 + end.minute)
                )
        return self.sessions[day]

    def ref(self, day: date) -> Decimal | None:
        """The day's typical spot level: strikes are near or far from this."""
        if day not in self.refs:
            closes = [c[3] for c in self.history(day).values()] or self.spot_values.get(day, [])
            self.refs[day] = median(closes) if closes else None
        return self.refs[day]

    def price(self, text: str) -> Decimal:
        found = self.prices.get(text)
        if found is None:
            found = Decimal(text)
            if not found.is_finite():
                raise InvalidOperation
            self.prices[text] = found
        return found

    def day(self, text: str) -> date | None:
        if text not in self.days:
            try:
                self.days[text] = date(int(text[6:10]), int(text[3:5]), int(text[:2]))
            except ValueError:
                self.days[text] = None
        return self.days[text]

    def read(self, rows: Iterable[list[str]], member: _File | None) -> None:
        """One CSV. member is None for the spot file."""
        counts = self.out.counts
        iterator = iter(rows)
        header = next(iterator, [])
        self.out.headers[",".join(header)] += 1
        try:
            at = [header.index(name) for name in COLUMNS]
        except ValueError:
            counts["unknown_header"] += 1
            return
        prefix = "spot_" if member is None else ""
        seen: dict[tuple[date, int, int], tuple[str, ...]] = {}
        previous: tuple[date, int, int] | None = None
        oi_before: tuple[date, int, int] | None = None  # day, minute, oi
        changed_at: tuple[date, int] | None = None
        tickers: Counter[str] = Counter()
        per_day: dict[date, set[int]] = {}
        for row in iterator:
            try:
                stated, stamp, o, h, low, c, v, i, ticker = (row[n] for n in at)
                if not _STAMP.match(stamp):
                    raise ValueError
                day = self.day(stamp[:10])
                if day is None:
                    raise ValueError
                minute = int(stamp[11:13]) * 60 + int(stamp[14:16])
                second = int(stamp[17:19])
                opened, high, lowest, close = map(self.price, (o, h, low, c))
                volume, interest = int(Decimal(v)), int(Decimal(i))
            except (ValueError, IndexError, InvalidOperation):
                counts["bad_row"] += 1
                continue
            counts[prefix + "rows"] += 1
            counts["date_column_mismatch"] += stated != day.isoformat()
            counts["nonzero_seconds"] += second != 0
            key = (day, minute, second)
            values = (o, h, low, c, v, i)
            if key in seen:
                counts["duplicate"] += 1
                counts["duplicate_differing"] += seen[key] != values
            elif previous is not None and key < previous:
                counts["out_of_order"] += 1
            seen[key] = values
            previous = key
            counts["high_below_low"] += high < lowest
            counts["outside_high_low"] += not (
                lowest <= opened <= high and lowest <= close <= high
            )
            counts["not_positive"] += min(opened, high, lowest, close) <= 0
            counts["negative_volume"] += volume < 0
            counts["negative_oi"] += interest < 0
            tickers[ticker] += 1

            session = self.session(day)
            after = day > self.out.expiry
            counts["after_expiry"] += after
            counts["no_session_day"] += session is None
            inside = session is not None and minute in session
            counts["outside_session"] += member is not None and session is not None and not inside

            if member is None:
                self.out.spot_days.add(day)
                counts["spot_flat"] += opened == high == lowest == close
                counts["spot_zero_volume"] += volume == 0
                if inside:
                    per_day.setdefault(day, set()).add(minute)
                    self.spot_values.setdefault(day, []).append(close)
                    self.compare_spot(day, minute, close)
                elif session is not None and minute < min(session):
                    counts["spot_pre_open"] += 1
                    self.out.pre_open[minute] += 1
                elif session is not None:
                    counts["spot_other_off_session"] += 1
                continue

            self.out.option_days.add(day)
            if session is not None and not inside:
                self.out.off_minutes[minute] += 1
            counts["close_on_tick"] += (close * 20) % 1 == 0
            counts["zero_volume"] += volume == 0
            if volume > 0:
                counts["traded"] += 1
                self.out.volume_gcd = math.gcd(self.out.volume_gcd, volume)
                for lot in LOTS:
                    counts[f"volume_div_{lot}"] += volume % lot == 0
            counts["oi_zero"] += interest == 0
            self.out.oi_gcd = math.gcd(self.out.oi_gcd, interest)
            if oi_before is not None and oi_before[0] == day and minute > oi_before[1]:
                counts["oi_pairs"] += 1
                if interest != oi_before[2]:
                    counts["oi_changed"] += 1
                    if changed_at is not None and changed_at[0] == day:
                        self.out.oi_gaps[minute - changed_at[1]] += 1
                    changed_at = (day, minute)
            oi_before = (day, minute, interest)
            if inside and not after:
                per_day.setdefault(day, set()).add(minute)
                ref = self.ref(day)
                if volume > 0 and ref and abs(member.strike / ref - 1) <= _PARITY_BAND:
                    member.closes.setdefault(day, {})[minute] = close

        if member is None:
            for minutes in per_day.values():
                self.out.bars_per_day[len(minutes)] += 1
                self.out.first_minute[min(minutes)] += 1
                self.out.last_minute[max(minutes)] += 1
            for ticker, n in tickers.items():
                if ticker != "Nifty 50":
                    counts["spot_other_ticker"] += n
        else:
            member.minutes = {day: len(minutes) for day, minutes in per_day.items()}
            for day, minutes in per_day.items():
                self.option_minutes.setdefault(day, set()).update(minutes)
            for ticker, n in tickers.items():
                self.ticker(ticker, n, member)

    def compare_spot(self, day: date, minute: int, value: Decimal) -> None:
        candles = self.history(day)
        starting, ending = candles.get(minute), candles.get(minute - 1)
        if starting is None or ending is None or value <= 0:
            return
        counts = self.out.counts
        counts["spot_compared"] += 1
        matches = {
            "spot_eq_open_starting": value == starting[0],
            "spot_eq_close_starting": value == starting[3],
            "spot_eq_open_ending": value == ending[0],
            "spot_eq_close_ending": value == ending[3],
        }
        for name, equal in matches.items():
            counts[name] += equal
        counts["spot_eq_none"] += not any(matches.values())
        counts["spot_in_range_starting"] += starting[1] >= value >= starting[2]
        counts["spot_in_range_ending"] += ending[1] >= value >= ending[2]
        for name, other in (
            ("open_starting", starting[0]),
            ("close_starting", starting[3]),
            ("close_ending", ending[3]),
        ):
            self.errors.setdefault(name, []).append(float(abs(value - other) / value))
        self.scales.append(float(value / ending[3]))

    def ticker(self, ticker: str, rows: int, member: _File) -> None:
        found = _TICKER.match(ticker)
        if found is None:
            shape = re.sub(r"\d", "9", re.sub(r"[A-Za-z]", "A", ticker))
            self.out.tickers[f"other: {shape}"] += rows
            self.out.counts["ticker_mismatch"] += rows
            return
        day, month, year, side, strike = found.groups()
        self.out.tickers[f"ddMMMyy {'CE/PE' if len(side) == 2 else 'C/P'}"] += rows
        named = None
        if month in _MONTHS:
            named = (2000 + int(year), _MONTHS.index(month) + 1, int(day))
        expiry = self.out.expiry
        if (
            named != (expiry.year, expiry.month, expiry.day)
            or side[0] != member.side[0]
            or Decimal(strike) != member.strike
        ):
            self.out.counts["ticker_mismatch"] += rows

    def finish(self) -> Audit:
        out = self.out
        out.strikes = tuple(sorted({f.strike for f in self.files}))
        out.spacing = Counter(b - a for a, b in zip(out.strikes, out.strikes[1:], strict=False))
        sides: dict[Decimal, set[str]] = {}
        for f in self.files:
            sides.setdefault(f.strike, set()).add(f.side)
        out.counts["one_sided_strikes"] = sum(len(s) == 1 for s in sides.values())
        days = sorted(self.option_minutes)
        if days:
            for minutes in self.option_minutes.values():
                out.option_first_minute[min(minutes)] += 1
                out.option_last_minute[max(minutes)] += 1
            self.count_missing(days)
            self.measure_window(days)
        if self.errors:
            out.spot_error = {name: median(v) for name, v in self.errors.items()}
            out.spot_scale = median(self.scales)
        out.parity = self.parity(days)
        return out

    def count_missing(self, days: Sequence[date]) -> None:
        counts = self.out.counts
        for day in days:
            ref, session = self.ref(day), self.sessions[day]
            if not ref or session is None:
                continue
            left = (self.out.expiry - day).days
            bucket = BUCKETS[min(max(left, 0) // 7, len(BUCKETS) - 1)]
            for f in self.files:
                distance = abs(f.strike / ref - 1)
                band = "near" if distance <= _NEAR else "far" if distance >= _FAR else "mid"
                present = f.minutes.get(day, 0)
                counts[f"{band}_{bucket}_expected"] += len(session)
                counts[f"{band}_{bucket}_missing"] += len(session) - present
                counts[f"{band}_{bucket}_strike_days"] += 1
                counts[f"{band}_{bucket}_absent_days"] += present == 0
        counts["files_starting_late"] = sum(
            bool(f.minutes) and min(f.minutes) > days[0] for f in self.files
        )
        counts["files_ending_early"] = sum(
            bool(f.minutes) and max(f.minutes) < days[-1] for f in self.files
        )

    def measure_window(self, days: Sequence[date]) -> None:
        lows, highs = [], []
        for day in days:
            ref = self.ref(day)
            present = [f.strike for f in self.files if day in f.minutes]
            if ref and present:
                lows.append(float(min(present) / ref - 1))
                highs.append(float(max(present) / ref - 1))
        if lows:
            self.out.band = (median(lows), median(highs))
        # A strike that has appeared and then has no row at all on a later day.
        for f in self.files:
            if f.minutes:
                later = [d for d in days if d >= min(f.minutes)]
                self.out.counts["strike_days_since_first"] += len(later)
                self.out.counts["strike_days_without_data"] += sum(
                    d not in f.minutes for d in later
                )
        ends = []
        for day in (days[0], days[-1]):
            ref = self.ref(day)
            present = [f.strike for f in self.files if day in f.minutes]
            if not ref or not present:
                return
            ends += [float(min(present) / ref - 1), float(max(present) / ref - 1)]
        self.out.window = (ends[0], ends[1], ends[2], ends[3])

    def parity(self, days: Sequence[date]) -> Parity | None:
        calls = {f.strike: f.closes for f in self.files if f.side == "CE"}
        puts = {f.strike: f.closes for f in self.files if f.side == "PE"}
        paired = sorted(calls.keys() & puts.keys())
        if not paired:
            return None
        residuals: dict[int, list[float]] = {s: [] for s in SHIFTS}
        spreads: dict[int, list[float]] = {s: [] for s in SHIFTS}
        ratios: list[float] = []
        for day in days:
            candles = self.history(day)
            today: dict[int, list[float]] = {s: [] for s in SHIFTS}
            for minute, candle in candles.items():
                if any(minute + s not in candles for s in SHIFTS):
                    continue
                spot = candle[3]
                strike = min(paired, key=lambda k: abs(k - spot))
                call = calls[strike].get(day, {}).get(minute)
                put = puts[strike].get(day, {}).get(minute)
                if call is None or put is None:
                    continue
                for shift in SHIFTS:
                    other = candles[minute + shift][3]
                    today[shift].append(float((call - put + strike - other) / other))
                ratios.append(float(call / spot))
            for shift, values in today.items():
                if values:
                    centre = median(values)
                    residuals[shift] += values
                    spreads[shift] += [abs(v - centre) for v in values]
        if not ratios:
            return None
        fit = {s: median(v) for s, v in spreads.items()}
        return Parity(
            samples=len(ratios),
            median={s: median(v) for s, v in residuals.items()},
            p95={s: _percentile([abs(x) for x in v], 0.95) for s, v in residuals.items()},
            fit=fit,
            best_shift=min(SHIFTS, key=lambda s: (fit[s], abs(s))),
            call_ratio=median(ratios),
        )


def _percentile(values: Sequence[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(share * len(ordered)) - 1)]


def expiry_of(path: Path) -> date | None:
    try:
        return datetime.strptime(path.stem, "%Y%m%d").date()
    except ValueError:
        return None


def _rows(archive: zipfile.ZipFile, name: str) -> Iterable[list[str]]:
    with archive.open(name) as raw:
        yield from csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace"))


def audit_zip(path: Path, history: History, calendar: FileCalendar) -> Audit:
    expiry = expiry_of(path)
    if expiry is None:
        raise ValueError(f"not named after an expiry: {path.name}")
    state = _Zip(expiry, history, calendar)
    counts = state.out.counts
    with zipfile.ZipFile(path, "r") as archive:
        infos = {i.filename: i for i in archive.infolist()}
        counts["members"] = len(infos)
        # The spot file first: it stands in for a day the stored history does not have.
        if SPOT_MEMBER in infos:
            counts["spot_files"] = 1
            state.read(_rows(archive, SPOT_MEMBER), None)
        for name, info in sorted(infos.items()):
            if name == SPOT_MEMBER:
                continue
            found = _MEMBER.match(name)
            if found is None:
                counts["other_members"] += 1
                state.out.other_names[name] += 1
                continue
            strike, side, named = found.groups()
            counts["option_files"] += 1
            counts["name_expiry_mismatch"] += named != f"{expiry:%Y%m%d}"
            state.out.members[f"{strike}{side}"] = (info.CRC, info.file_size)
            member = _File(Decimal(strike), side)
            state.files.append(member)
            state.read(_rows(archive, name), member)
    return state.finish()


def compare(first: Path, second: Path) -> tuple[int, int]:
    """(rows at the same strike, side and time in both zips, those with equal close and volume)."""
    common = equal = 0
    with zipfile.ZipFile(first, "r") as a, zipfile.ZipFile(second, "r") as b:
        names = [
            {m.group(1) + m.group(2): n for n in z.namelist() if (m := _MEMBER.match(n))}
            for z in (a, b)
        ]
        for key in sorted(names[0].keys() & names[1].keys()):
            tables = []
            for archive, name in ((a, names[0][key]), (b, names[1][key])):
                rows = iter(_rows(archive, name))
                header = next(rows, [])
                at = [header.index(c) for c in ("Timestamp", "Close", "Volume")]
                tables.append(
                    {r[at[0]]: (r[at[1]], r[at[2]]) for r in rows if len(r) == len(header)}
                )
            shared = tables[0].keys() & tables[1].keys()
            common += len(shared)
            equal += sum(tables[0][s] == tables[1][s] for s in shared)
    return common, equal


def expected_expiries(calendar: FileCalendar, start: date, end: date) -> dict[date, str]:
    """The NIFTY expiries the calendar's rules give between two dates, weekly or monthly."""
    found: dict[date, str] = {}
    for rule, kind in (("weekly_nearest", "weekly"), ("monthly_nearest", "monthly")):
        day = start
        while day <= end:
            moment = datetime.combine(day, time(9, 0), EXCHANGE_TZ)
            try:
                expiry = calendar.next_expiry("NIFTY", rule, moment)
            except CalendarError:
                break
            if expiry > end:
                break
            found[expiry] = kind
            day = expiry + timedelta(days=1)
    return dict(sorted(found.items()))


# --- Printing ---------------------------------------------------------------------------


def _clock(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _share(part: int, whole: int) -> str:
    return "n/a" if whole == 0 else f"{part / whole:.4%}"


def _tally(counter: Counter[int], text: Callable[[int], str] = str, limit: int = 12) -> str:
    shown = ", ".join(f"{text(k)} x{n}" for k, n in counter.most_common(limit))
    more = len(counter) - limit
    return (shown or "none") + (f" (and {more} more values)" if more > 0 else "")


def _dates(days: Iterable[date], limit: int = 60) -> str:
    ordered = sorted(days)
    shown = ", ".join(map(str, ordered[:limit]))
    more = f" (and {len(ordered) - limit} more)" if len(ordered) > limit else ""
    return f"{len(ordered)}: {shown}{more}" if ordered else "0"


def _ratio(value: float) -> str:
    return f"{value:+.5%}"


def summary(audits: Sequence[Audit], calendar: FileCalendar) -> list[str]:
    total: Counter[str] = Counter()
    headers: Counter[str] = Counter()
    tickers: Counter[str] = Counter()
    gaps: Counter[int] = Counter()
    bars: Counter[int] = Counter()
    first: Counter[int] = Counter()
    last: Counter[int] = Counter()
    pre: Counter[int] = Counter()
    option_first: Counter[int] = Counter()
    option_last: Counter[int] = Counter()
    for a in audits:
        total.update(a.counts)
        headers.update(a.headers)
        tickers.update(a.tickers)
        gaps.update(a.oi_gaps)
        bars.update(a.bars_per_day)
        first.update(a.first_minute)
        last.update(a.last_minute)
        pre.update(a.pre_open)
        option_first.update(a.option_first_minute)
        option_last.update(a.option_last_minute)

    lines = ["== totals =="]
    lines += [f"{name}: {total[name]}" for name in sorted(total)]
    lines += ["== headers =="] + [f"{n} files: {h}" for h, n in headers.most_common()]
    lines += ["== ticker formats (rows) =="] + [f"{t}: {n}" for t, n in tickers.most_common()]
    lines += [
        "== times ==",
        f"spot bars per session day: {_tally(bars)}",
        f"spot first minute: {_tally(first, _clock)}",
        f"spot last minute: {_tally(last, _clock)}",
        f"spot pre-open rows by minute: {_tally(pre, _clock)}",
        f"options first minute (any strike): {_tally(option_first, _clock)}",
        f"options last minute (any strike): {_tally(option_last, _clock)}",
        f"minutes between OI changes: {_tally(gaps)}",
    ]

    lines.append("== coverage ==")
    years = sorted({a.expiry.year for a in audits})
    for year in years:
        of_year = [a for a in audits if a.expiry.year == year]
        weekdays = Counter(f"{a.expiry:%a}" for a in of_year)
        shown = ", ".join(f"{d} x{n}" for d, n in weekdays.most_common())
        lines.append(
            f"{year}: {len(of_year)} expiries ({shown}); "
            f"year volume gcd {math.gcd(*(a.volume_gcd for a in of_year))}; "
            f"spot flat {_share(*_sums(of_year, 'spot_flat', 'spot_rows'))}; "
            f"spot zero volume {_share(*_sums(of_year, 'spot_zero_volume', 'spot_rows'))}"
        )
    have = {a.expiry for a in audits}
    start, end = date(2021, 1, 1), max(have)
    expected = expected_expiries(calendar, min(start, end.replace(month=1, day=1)), end)
    expected = {d: k for d, k in expected.items() if d >= min(have)}
    kinds = Counter(expected[d] for d in have if d in expected)
    lines += [
        f"first and last expiry: {min(have)}, {end}",
        f"matching the calendar's rules: weekly {kinds['weekly']}, monthly {kinds['monthly']}",
        "expiries the calendar expects and the data lacks: "
        + _dates(expected.keys() - have),
        "expiries in the data the calendar does not expect: "
        + _dates(have - expected.keys()),
        "last option day is before the expiry: "
        + _dates(a.expiry for a in audits if a.option_days and max(a.option_days) < a.expiry),
        "rows after the expiry: " + _dates(a.expiry for a in audits if a.counts["after_expiry"]),
    ]

    lines.append("== calendar ==")
    for label, days in (
        ("options", set().union(*(a.option_days for a in audits))),
        ("spot file", set().union(*(a.spot_days for a in audits))),
    ):
        covered = {d for d in days if d >= start}
        trading: set[date] = set()
        special: set[date] = set()
        if covered:
            try:
                trading = set(calendar.trading_days("NSE", start, max(covered)))
                for day in trading:
                    found = calendar.session("NSE", day)
                    if found is not None and found.kind != "regular":
                        special.add(day)
            except CalendarError:
                lines.append(f"{label}: the calendar does not cover these days")
                continue
        lines += [
            f"{label}: days {len(days)}, before 2021: {len(days - covered)}",
            f"{label}: calendar days with no data: {_dates(trading - covered)}",
            f"{label}: data days that are not calendar days: {_dates(covered - trading)}",
            f"{label}: special sessions present: {_dates(special & covered)}",
        ]
    return lines


def _sums(audits: Sequence[Audit], part: str, whole: str) -> tuple[int, int]:
    return sum(a.counts[part] for a in audits), sum(a.counts[whole] for a in audits)


COLUMNS_OUT = (
    "expiry", "day", "files", "strikes", "low", "high", "step", "days", "late files",
    "near miss", "far miss", "final near miss", "dup", "order", "hi<lo", "outside hl", "<=0",
    "ticker", "after", "off session", "vol gcd", "div 25", "div 50", "div 65", "div 75",
    "oi zero", "oi changed", "best shift", "samples", "med -1", "med 0", "med +1", "p95 -1",
    "p95 0", "p95 +1", "fit -1", "fit 0", "fit +1", "window first", "window last", "daily band",
)


def _missing(counts: Counter[str], band: str) -> tuple[int, int]:
    return (
        sum(counts[f"{band}_{b}_missing"] for b in BUCKETS),
        sum(counts[f"{band}_{b}_expected"] for b in BUCKETS),
    )


def by_year(audits: Sequence[Audit]) -> list[str]:
    lines = ["== by year =="]
    for year in sorted({a.expiry.year for a in audits}):
        of_year = [a for a in audits if a.expiry.year == year]
        c: Counter[str] = Counter()
        for a in of_year:
            c.update(a.counts)
        lines.append(f"{year}: rows {c['rows']}, spot rows {c['spot_rows']}")
        lines.append(
            "  faults: "
            + ", ".join(
                f"{name} {c[name]}"
                for name in (
                    "duplicate", "duplicate_differing", "negative_volume", "negative_oi",
                    "nonzero_seconds", "outside_session", "not_positive", "outside_high_low",
                )
            )
        )
        lines.append(
            "  spot value equals the candle's: "
            + ", ".join(
                f"{name.removeprefix('spot_eq_')} {_share(c[name], c['spot_compared'])}"
                for name in (
                    "spot_eq_open_starting", "spot_eq_close_starting",
                    "spot_eq_open_ending", "spot_eq_close_ending", "spot_eq_none",
                )
            )
            + "; inside high-low: "
            + ", ".join(
                f"{side} {_share(c[f'spot_in_range_{side}'], c['spot_compared'])}"
                for side in ("starting", "ending")
            )
        )
        lines.append(
            "  traded rows divisible by: "
            + ", ".join(f"{lot} {_share(c[f'volume_div_{lot}'], c['traded'])}" for lot in LOTS)
        )
        for band in ("near", "mid", "far"):
            lines.append(
                f"  {band} missing minutes (whole strike-days absent): "
                + ", ".join(
                    f"{b} {_share(c[f'{band}_{b}_missing'], c[f'{band}_{b}_expected'])}"
                    f" ({_share(c[f'{band}_{b}_absent_days'], c[f'{band}_{b}_strike_days'])})"
                    for b in BUCKETS
                )
            )
        weeks = Counter(len(a.option_days) for a in of_year)
        lines.append(f"  sessions with data per expiry: {_tally(weeks, limit=20)}")
    off: Counter[int] = Counter()
    names: Counter[str] = Counter()
    for a in audits:
        off.update(a.off_minutes)
        names.update(a.other_names)
    lines.append(f"option rows outside the session, by minute: {_tally(off, _clock, limit=25)}")
    lines.append(f"unexpected members: {dict(names)}")
    for name in ("duplicate", "negative_volume", "negative_oi", "nonzero_seconds",
                 "outside_session", "not_positive", "outside_high_low"):
        hit = [a.expiry for a in audits if a.counts[name]]
        lines.append(f"expiries with {name}: {_dates(hit, limit=12)}")
    return lines


def table(audits: Sequence[Audit]) -> list[str]:
    lines = ["|" + "|".join(COLUMNS_OUT) + "|", "|" + "---|" * len(COLUMNS_OUT)]
    for a in audits:
        c = a.counts
        traded, rows = c["traded"], c["rows"]
        cells = [
            str(a.expiry),
            f"{a.expiry:%a}",
            str(c["option_files"]),
            str(len(a.strikes)),
            str(min(a.strikes, default="-")),
            str(max(a.strikes, default="-")),
            "/".join(f"{k}x{n}" for k, n in a.spacing.most_common(3)),
            str(len(a.option_days)),
            str(c["files_starting_late"]),
            _share(*_missing(c, "near")),
            _share(*_missing(c, "far")),
            _share(c["near_d0_6_missing"], c["near_d0_6_expected"]),
        ]
        cells += [
            str(c[name])
            for name in (
                "duplicate", "out_of_order", "high_below_low", "outside_high_low",
                "not_positive", "ticker_mismatch", "after_expiry", "outside_session",
            )
        ]
        cells.append(str(a.volume_gcd))
        cells += [_share(c[f"volume_div_{lot}"], traded) for lot in LOTS]
        cells += [_share(c["oi_zero"], rows), _share(c["oi_changed"], c["oi_pairs"])]
        p = a.parity
        if p is None:
            cells += ["-"] * 11
        else:
            cells += [str(p.best_shift), str(p.samples)]
            for values in (p.median, p.p95, p.fit):
                cells += [_ratio(values[s]) for s in SHIFTS]
        if a.window is None:
            cells += ["-", "-", "-"]
        else:
            cells += [
                f"{a.window[0]:+.1%}..{a.window[1]:+.1%}",
                f"{a.window[2]:+.1%}..{a.window[3]:+.1%}",
                "-" if a.band is None else f"{a.band[0]:+.1%}..{a.band[1]:+.1%}",
            ]
        lines.append("|" + "|".join(cells) + "|")
    return lines


def overall(audits: Sequence[Audit]) -> list[str]:
    lines = ["== spot file against the stored candles =="]
    for name in ("open_starting", "close_starting", "close_ending"):
        values = [a.spot_error[name] for a in audits if name in a.spot_error]
        if values:
            lines.append(f"median distance to {name}: {median(values):.5%} of spot")
    scales = [a.spot_scale for a in audits if a.spot_scale is not None]
    if scales:
        lines.append(f"spot / stored close: {min(scales):.5f} .. {max(scales):.5f}")
    found = [a.parity for a in audits if a.parity is not None]
    if found:
        best = Counter(p.best_shift for p in found)
        shown = ", ".join(f"{s:+d} x{n}" for s, n in sorted(best.items()))
        lines += [
            "== parity ==",
            f"best shift by expiry: {shown}",
            f"at-the-money call / spot: {min(p.call_ratio for p in found):.3%} .. "
            f"{max(p.call_ratio for p in found):.3%}",
        ]
    return lines


# --- Command line -----------------------------------------------------------------------

_worker: tuple[History, FileCalendar] | None = None


def _job(path: Path, root: Path) -> Audit:
    global _worker
    if _worker is None:
        store = ParquetMarketDataStore(root / "data" / "market")
        _worker = stored_minutes(store), load_calendar(root / "config" / "calendars")
    return audit_zip(path, *_worker)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="audit_options", description=__doc__)
    parser.add_argument("--data", default="data/optionhistory", help="folder that holds the zips")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--tables", type=Path, help="write the per-expiry table to this file")
    args = parser.parse_args(argv)
    source = (REPOSITORY / args.data).resolve()
    if args.tables and args.tables.resolve().is_relative_to(source):
        print("the table may not be written inside the data folder")
        return 1
    found = sorted(source.rglob("*.zip"))
    paths = sorted((p for p in found if expiry_of(p)), key=lambda p: p.stem)
    if not paths:
        print(f"no zips named YYYYMMDD.zip under {args.data}")
        return 1

    global _worker
    _worker = None
    if args.jobs > 1:
        with ProcessPoolExecutor(args.jobs) as pool:
            audits = list(pool.map(_job, paths, [REPOSITORY] * len(paths)))
    else:
        audits = [_job(p, REPOSITORY) for p in paths]
    audits.sort(key=lambda a: a.expiry)
    calendar = load_calendar(REPOSITORY / "config" / "calendars")

    stems = Counter(p.stem for p in paths)
    lines = [
        f"zips: {len(paths)}, other zips: {len(found) - len(paths)}, "
        f"repeated names: {sum(n > 1 for n in stems.values())}, "
        f"bytes: {sum(p.stat().st_size for p in paths)}"
    ]
    lines += summary(audits, calendar) + overall(audits) + by_year(audits)

    lines.append("== overlap ==")
    seen: dict[tuple[int, int], set[date]] = {}
    for a in audits:
        for identity in a.members.values():
            seen.setdefault(identity, set()).add(a.expiry)
    repeated = [days for days in seen.values() if len(days) > 1]
    lines.append(f"option files with identical content in two zips: {len(repeated)}")
    for pair in zip(paths, paths[1:], strict=False):
        a_day, b_day = expiry_of(pair[0]), expiry_of(pair[1])
        assert a_day is not None and b_day is not None
        if (b_day - a_day).days <= 2:
            common, equal = compare(*pair)
            lines.append(
                f"{a_day} and {b_day}: rows at the same strike and time {common}, "
                f"equal close and volume {_share(equal, common)}"
            )

    print("\n".join(lines))
    if args.tables:
        args.tables.write_text("\n".join(table(audits)) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
