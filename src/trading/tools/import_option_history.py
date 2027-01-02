"""One weekly zip of the option history becomes stored 1m bars (card P5-7, step 1).

    python -m trading.tools.import_option_history ZIP --lot-size N [--allow-shrink]

For research only (decision 97). The zip is read in place: nothing is extracted, and nothing is
written beside it. The bars go to the dataset option_history of the market data store, with
`import.json` beside them naming what made them (`dataset_id`, `excluded`, `row_rules`, and each
zip's size, hash and lot size). The lot size is a research assumption of whoever runs this, not an
exchange fact. A zip already imported is refused if it, the lot size or the row rules differ.

The whole zip is read and checked before anything is written: an expiry the calendar cannot
explain, columns or file names that are not understood, or a price the store cannot hold refuses
the zip. A row that breaks a row rule (decision 100) is dropped and counted.

Printed: counts, dates, the time taken and the size on disk. Never a price or a line of a file.
No credentials, no network.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import time
import zipfile
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as wall_time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, NoReturn

from trading.core.calendar import CalendarError, load_calendar
from trading.core.clock import EXCHANGE_TZ
from trading.core.config import StorageConfig
from trading.core.events import BarEvent
from trading.core.interfaces import Calendar
from trading.core.models import InstrumentRecord, StoredBar
from trading.core.types import (
    BarDataset,
    BrokerName,
    InstrumentId,
    InstrumentKind,
    OptionType,
    Timeframe,
    option_id,
)
from trading.storage.parquet import ParquetMarketDataStore
from trading.storage.sqlite import StorageError

REPOSITORY = Path(__file__).resolve().parents[3]
SOURCE = BrokerName("optionhistory")
ROW_RULES = "1"  # decision 100; a change to a rule changes this
REASONS = (  # a row is dropped for the first that fits
    "bad_row",
    "nonzero_seconds",
    "stamp_1530",
    "after_expiry",
    "not_positive",
    "invalid_ohlc",
    "negative_volume",
    "duplicate",
)
LEFT_OUT_ZIPS = ("20250925.zip", "20251224.zip")  # decision 98
EXCLUDED = (*LEFT_OUT_ZIPS, "nifty_future_20260330.csv", "nifty_future_20260428.csv")

_UNDERLYING = "NIFTY"
_TICK = Decimal("0.05")
_PRICE_STEP = Decimal("0.0001")  # what the store holds
_COLUMNS = ("Timestamp", "Open", "High", "Low", "Close", "Volume")  # OI is not read
_OPTION_FILE = re.compile(r"(\d+(?:\.\d+)?)(CE|PE)_(\d{8})\.csv")
_STAMP = re.compile(r"(\d{2})-(\d{2})-(\d{4}) (\d{2}):(\d{2}):(\d{2})")
_MINUTE = timedelta(minutes=1)
_RECORD = "import.json"
_USAGE = "usage: import_option_history ZIP --lot-size N [--allow-shrink]"

# start, instrument, open, high, low, close, volume
_Row = tuple[datetime, InstrumentId, Decimal, Decimal, Decimal, Decimal, int]
Show = Callable[[str], None]


class _Refused(Exception):
    """The zip is not imported. The message carries no data from it."""


class _BadArguments(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:  # argparse would echo the arguments
        raise _BadArguments


@dataclass
class _Read:
    """What one zip holds, checked and not yet written."""

    rows: dict[date, list[_Row]] = field(default_factory=dict)
    contracts: dict[InstrumentId, tuple[Decimal, OptionType]] = field(default_factory=dict)
    first_day: dict[InstrumentId, date] = field(default_factory=dict)
    dropped: Counter[str] = field(default_factory=Counter)
    read: int = 0
    files: int = 0
    not_opened: int = 0


def _named_date(text: str) -> date | None:
    try:
        return datetime.strptime(text, "%Y%m%d").date()
    except ValueError:
        return None


def _expiry(calendar: Calendar, named: date) -> date:
    """The calendar's expiry on the file's date, or else the day before it (decision 101)."""
    for day in (named, named - timedelta(days=1)):
        try:
            midnight = datetime.combine(day, wall_time(), EXCHANGE_TZ)
            return calendar.next_expiry(_UNDERLYING, day, midnight)
        except CalendarError:
            continue
    raise _Refused("the calendar has no expiry on the file's date or the day before it")


_Parsed = tuple[datetime, int, list[Decimal], int]  # minute, its seconds, four prices, volume


def _parse(row: Sequence[str], at: Sequence[int]) -> _Parsed | None:
    """None for a row that is not understood."""
    try:
        stamp, *prices, volume = (row[n] for n in at)
        found = _STAMP.fullmatch(stamp)
        if found is None:
            return None
        day, month, year, hour, minute, second = map(int, found.groups())
        start = datetime(year, month, day, hour, minute, tzinfo=EXCHANGE_TZ)
        values = [Decimal(p) for p in prices]
        count = Decimal(volume)
        if not all(v.is_finite() for v in (*values, count)) or count != int(count):
            return None
        return start, second, values, int(count)
    except (IndexError, ValueError, InvalidOperation):
        return None


def _csv_rows(archive: zipfile.ZipFile, name: str) -> Iterator[list[str]]:
    with archive.open(name) as raw:
        yield from csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace"))


def _read_member(
    out: _Read,
    rows: Iterator[list[str]],
    instrument_id: InstrumentId,
    closes_at: datetime,
    seen: set[datetime],
) -> None:
    header = next(rows, [])
    try:
        at = [header.index(name) for name in _COLUMNS]
    except ValueError:
        raise _Refused("an option file does not have the expected columns") from None
    for row in rows:
        out.read += 1
        parsed = _parse(row, at)
        if parsed is None:
            out.dropped["bad_row"] += 1
            continue
        start, second, prices, volume = parsed
        opened, high, low, close = prices
        if second:
            reason = "nonzero_seconds"
        elif (start.hour, start.minute) == (15, 30):
            reason = "stamp_1530"
        elif start >= closes_at:
            reason = "after_expiry"
        elif min(prices) <= 0:
            reason = "not_positive"
        elif not (low <= opened <= high and low <= close <= high):
            reason = "invalid_ohlc"
        elif volume < 0:
            reason = "negative_volume"
        elif start in seen:
            reason = "duplicate"
        else:
            try:
                exact = all(p == p.quantize(_PRICE_STEP) for p in prices)
            except InvalidOperation:
                exact = False
            if not exact:
                raise _Refused("a price cannot be stored exactly (four decimal places)")
            seen.add(start)
            day = start.date()
            out.rows.setdefault(day, []).append(
                (start, instrument_id, opened, high, low, close, volume)
            )
            out.first_day[instrument_id] = min(day, out.first_day.get(instrument_id, day))
            continue
        out.dropped[reason] += 1


def _read_zip(path: Path, named: date, expiry: date, closes_at: datetime) -> _Read:
    out = _Read()
    seen: dict[InstrumentId, set[datetime]] = {}
    with zipfile.ZipFile(path, "r") as archive:
        for name in sorted(archive.namelist()):
            found = _OPTION_FILE.fullmatch(name)
            if found is None:  # the spot file, a futures file: never opened
                out.not_opened += 1
                continue
            strike_text, side, stated = found.groups()
            if stated != f"{named:%Y%m%d}":
                raise _Refused("an option file names another date than the zip")
            strike, opt_type = Decimal(strike_text), OptionType(side)
            instrument_id = option_id("NFO", _UNDERLYING, expiry, strike, opt_type)
            out.contracts[instrument_id] = (strike, opt_type)
            out.files += 1
            _read_member(
                out,
                _csv_rows(archive, name),
                instrument_id,
                closes_at,
                seen.setdefault(instrument_id, set()),
            )
    if not out.files:
        raise _Refused("the zip has no option files")
    return out


def _synthesised(read: _Read, expiry: date, lot_size: int) -> dict[InstrumentId, InstrumentRecord]:
    """Expired contracts are in no instrument dump. These have no broker name (decision 104)."""
    return {
        instrument_id: InstrumentRecord(
            instrument_id=instrument_id,
            kind=InstrumentKind.OPT,
            exchange="NFO",
            underlying=_UNDERLYING,
            expiry=expiry,
            strike=strike,
            opt_type=opt_type,
            isin=None,
            lot_size=lot_size,
            tick_size=_TICK,
            valid_from=read.first_day[instrument_id],
            valid_to=expiry,
            brokers=(),
            synthesised=True,
        )
        for instrument_id, (strike, opt_type) in read.contracts.items()
        if instrument_id in read.first_day
    }


def _bar(row: _Row) -> StoredBar:
    start, instrument_id, opened, high, low, close, volume = row
    end = start + _MINUTE
    bar = BarEvent(
        ts=end,
        instrument_id=instrument_id,
        timeframe=Timeframe("1m"),
        open=opened,
        high=high,
        low=low,
        close=close,
        volume=volume,
        start_ts=start,
        end_ts=end,
        source=SOURCE,
        is_backfill=True,
    )
    return StoredBar(bar, frozenset({SOURCE}))


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _load_record(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    zips: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))["zips"]
    return zips


def _save_record(path: Path, zips: dict[str, Any]) -> None:
    """`dataset_id` is empty while any zip is only partly written."""
    dataset_id = None
    if all(entry["complete"] for entry in zips.values()):
        lines = "".join(
            "{} {size} {sha256} {lot_size} {row_rules}\n".format(name, **zips[name])
            for name in sorted(zips)
        )
        dataset_id = hashlib.sha256(lines.encode()).hexdigest()
    record = {
        "dataset_id": dataset_id,
        "excluded": list(EXCLUDED),
        "row_rules": ROW_RULES,
        "zips": dict(sorted(zips.items())),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(f"{path.name}.new")
    new.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    os.replace(new, path)


def _check_record(zips: dict[str, Any], name: str, expiry: date, made: dict[str, Any]) -> None:
    """Refuses what would leave the stored data and its record saying different things."""
    again = "; remove the option_history folder and import again"
    if any("lot_size" not in entry for entry in zips.values()):
        raise _Refused("import.json is from an earlier version of this tool" + again)
    if any(entry["row_rules"] != made["row_rules"] for entry in zips.values()):
        raise _Refused("the stored data was imported under other row rules" + again)
    if any(n != name and z["expiry"] == expiry.isoformat() for n, z in zips.items()):
        raise _Refused("another zip with this expiry is already imported; it would be replaced")
    before = zips.get(name)
    if before is None:
        return
    if before["sha256"] != made["sha256"]:
        raise _Refused("the zip has changed since it was imported" + again)
    if before["lot_size"] != made["lot_size"]:
        raise _Refused("the zip was imported with another lot size" + again)


def _import(path: Path, lot_size: int, allow_shrink: bool, root: Path, show: Show) -> None:
    if path.name in LEFT_OUT_ZIPS:
        raise _Refused("this zip is left out (decision 98)")
    named = _named_date(path.stem) if re.fullmatch(r"\d{8}\.zip", path.name) else None
    if named is None:
        raise _Refused("the file must be named YYYYMMDD.zip")
    calendar = load_calendar(root / "config" / "calendars")
    expiry = _expiry(calendar, named)
    session = calendar.session("NSE", expiry)
    usual = datetime.combine(expiry, wall_time(15, 30), EXCHANGE_TZ)
    closes_at = session.close if session else usual

    market = root / StorageConfig().market_data
    dataset = market / "bars" / BarDataset.OPTION_HISTORY.value
    zips = _load_record(dataset / _RECORD)
    made = {
        "size": path.stat().st_size,
        "sha256": _sha256(path),
        "lot_size": lot_size,
        "row_rules": ROW_RULES,
    }
    _check_record(zips, path.name, expiry, made)

    read = _read_zip(path, named, expiry, closes_at)
    days = [d.isoformat() for d in sorted(read.rows)]
    records = _synthesised(read, expiry, lot_size)
    entry = {**made, "expiry": expiry.isoformat(), "days": days}
    zips[path.name] = {**entry, "complete": False}
    _save_record(dataset / _RECORD, zips)

    store = ParquetMarketDataStore(market)
    written = replaced = 0
    for day in sorted(read.rows):
        counts = store.write_bars(
            BarDataset.OPTION_HISTORY,
            day,
            [_bar(row) for row in read.rows[day]],
            records,
            allow_shrink=allow_shrink,
        )
        written += counts.written
        replaced += counts.replaced
    zips[path.name] = {**entry, "complete": True}
    _save_record(dataset / _RECORD, zips)

    size = sum(
        file.stat().st_size
        for file in dataset.glob(
            f"trade_date=*/underlying={_UNDERLYING}/expiry={expiry.isoformat()}/*.parquet"
        )
    )
    show(f"zip: {path.name}, expiry: {expiry.isoformat()}")
    show(f"option files read: {read.files}, files not opened: {read.not_opened}")
    show(f"rows read: {read.read}, written: {written}, dropped: {sum(read.dropped.values())}")
    for reason in REASONS:
        if read.dropped[reason]:
            show(f"dropped, {reason}: {read.dropped[reason]}")
    show(f"days: {len(days)}, contracts: {len(records)}, replaced: {replaced}")
    show(f"size on disk: {size} bytes (the zip: {entry['size']} bytes)")


def run(
    argv: Sequence[str],
    *,
    root: Path,
    show: Show,
    timer: Callable[[], float] = time.perf_counter,
) -> int:
    parser = _Parser(prog="import_option_history", add_help=False)
    parser.add_argument("zip", type=Path)
    parser.add_argument("--lot-size", type=int, required=True)
    parser.add_argument("--allow-shrink", action="store_true")
    try:
        args = parser.parse_args(argv)
        if args.lot_size <= 0:
            raise _BadArguments
    except _BadArguments:
        show(_USAGE)
        return 2
    started = timer()
    try:
        _import(args.zip, args.lot_size, args.allow_shrink, root, show)
    except _Refused as refused:
        show(f"refused: {refused}")
        return 1
    except StorageError as error:  # names a field or a file, never a value
        show(f"error: {error}")
        if "allow_shrink" in str(error):
            show("to replace it with fewer rows, run again with --allow-shrink")
        return 1
    except Exception as error:  # the type only: a message could quote the data
        show(f"error: {type(error).__name__}")
        return 1
    show(f"time: {timer() - started:.1f} s")
    return 0


def main() -> int:
    return run(sys.argv[1:], root=REPOSITORY, show=print)


if __name__ == "__main__":
    sys.exit(main())
