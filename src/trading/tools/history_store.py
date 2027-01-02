"""Stores the validated index history as bars (card P2-6, step B).

    python -m trading.tools.import_history store [--reference-db PATH] [--allow-shrink]

Offline: no login, no credentials, no network. Reads the saved responses, checks each day as
`history_parser` does and writes every accepted day to the BROKER_HISTORY dataset, one write a day
and index. A refused day is not written, whether its refusal is known or new. Nor is a day the
calendar does not explain (decision 69).

Storing again replaces the same days with the same bars. A day that would get fewer rows than it
has stops the run, unless --allow-shrink is given. The stored data is private (decision 51).

Printed: counts, index names and dates. Never a price.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from trading.core.calendar import load_calendar
from trading.core.config import StorageConfig
from trading.core.models import InstrumentRecord, StoredBar
from trading.core.types import BarDataset, InstrumentId
from trading.sessions.zerodha import BROKER
from trading.storage.parquet import ParquetMarketDataStore
from trading.storage.sqlite import SqliteInstrumentStore, StorageError
from trading.tools.history_parser import DayCandles, is_known, read_index
from trading.tools.import_history import (
    HISTORY_DIR,
    INDICES,
    BadArguments,
    Index,
    IndexNotInDatabase,
)


@dataclass(slots=True)
class _Counts:
    days: int = 0
    bars: int = 0
    replaced: int = 0
    unexplained: int = 0  # days not written: the calendar does not explain them
    known: int = 0  # days refused
    new: int = 0


def _options(argv: Sequence[str]) -> tuple[Path, bool]:
    """No argument is ever repeated in an error."""
    refused = BadArguments("the arguments are not those of the usage line")
    database = StorageConfig().reference_db
    allow_shrink = False
    rest = list(argv)
    while rest:
        name = rest.pop(0)
        if name == "--allow-shrink":
            allow_shrink = True
        elif name == "--reference-db" and rest and "://" not in rest[0]:
            database = rest.pop(0)
        else:
            raise refused
    return Path(database), allow_shrink


def _records(database: Path) -> dict[InstrumentId, InstrumentRecord]:
    """The latest snapshot's indices. Their columns do not depend on the day of a bar."""
    store = SqliteInstrumentStore(database, read_only=True)
    loaded = store.load(None, [index.underlying for index in INDICES]).records
    found = {record.instrument_id: record for record in loaded}
    if any(index.instrument_id not in found for index in INDICES):
        raise IndexNotInDatabase("an index is not in the reference database")
    return {index.instrument_id: found[index.instrument_id] for index in INDICES}


def run(argv: Sequence[str], *, root: Path, show: Callable[[str], None]) -> int:
    """0 only if every index had files, all were read, no new day was refused and every other
    day was stored."""
    try:
        database, allow_shrink = _options(argv)
        calendar = load_calendar(root / "config" / "calendars")
        instruments = _records(root / database)
        store = ParquetMarketDataStore(root / StorageConfig().market_data)
        code = 0
        for index in INDICES:
            counts = _Counts()
            history = read_index(
                root / HISTORY_DIR / "minute" / index.name,
                index,
                calendar,
                keep_bars=False,  # each day is written as it is read
                on_day=_writer(store, index, instruments, allow_shrink, counts),
            )
            if not history.days:
                show(f"{index.name}: {'no candles' if history.files else 'no files'}")
                code = 1
                continue
            show(
                f"{index.name}: days written: {counts.days}, bars: {counts.bars}, "
                f"replaced: {counts.replaced}"
            )
            show(
                f"{index.name}: days not written (refused): {counts.known + counts.new} "
                f"(known: {counts.known}, new: {counts.new})"
            )
            show(
                f"{index.name}: days not written (the calendar does not explain them): "
                f"{counts.unexplained}"
            )
            if history.unreadable_files or history.unplaced_candles:
                show(
                    f"{index.name}: files not understood: {history.unreadable_files}, candles "
                    f"outside their file's range or without a date: {history.unplaced_candles}"
                )
                code = 1
            if counts.new:
                code = 1
    except _Stopped as stopped:
        show(f"{stopped}")
        if "allow_shrink" in str(stopped):
            show("to replace it with fewer rows, run again with --allow-shrink")
        show("the days before it are stored; run again to go on")
        return 1
    except Exception as error:  # the type only: a message could quote the data
        show(f"error: {type(error).__name__}")
        return 1
    return code


class _Stopped(Exception):
    """A day could not be stored. The text holds names, dates and counts only."""


def _writer(
    store: ParquetMarketDataStore,
    index: Index,
    instruments: dict[InstrumentId, InstrumentRecord],
    allow_shrink: bool,
    counts: _Counts,
) -> Callable[[DayCandles], None]:
    def write(day: DayCandles) -> None:
        if day.refused:
            if is_known(index, day):
                counts.known += 1
            else:
                counts.new += 1
            return
        if day.outside:
            counts.unexplained += 1
            return
        bars = [StoredBar(bar, frozenset({BROKER})) for bar in day.bars]
        try:
            done = store.write_bars(
                BarDataset.BROKER_HISTORY,
                day.day,
                bars,
                instruments,
                allow_shrink=allow_shrink,
            )
        except StorageError as error:  # a SafeMessageError: no data values in it
            raise _Stopped(f"{index.name}: stopped at {day.day}: {error}") from None
        counts.days += 1
        counts.bars += done.written
        counts.replaced += done.replaced

    return write
