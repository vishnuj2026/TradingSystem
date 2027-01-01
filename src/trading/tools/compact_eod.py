"""End of day: a day's journal becomes stored ticks and 1m bars (spec 5.14, card P2-4).

    python -m trading.tools.compact_eod --journal FOLDER --day YYYY-MM-DD [--config FILE]
        [--allow-shrink]

Every journaled tick is stored. The bars are built by the hub's own code, fed the ticks at the
times they arrived, so that they are the bars a run saw. A bar is left out if it overlaps a time
the process was down, or if the journal does not show that it was heard to its end: the latest of
the last tick's arrival and the clean-stop marker must be the journal's batch wait and the bar grace
after the bar's end (decision 71). A day with ticks and no calendar session is refused.

A partition is not replaced by a smaller one without --allow-shrink. If the bars cannot be written
after the ticks were, the message says so: run again.

Then the stored rows are counted again. The journal is not deleted. Printed: counts only.
No credentials, no network.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from trading.core.bus import InProcessEventBus
from trading.core.calendar import CalendarError, load_calendar
from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.config import ConfigError, HubConfig, StorageConfig, load_config
from trading.core.errors import SafeMessageError
from trading.core.events import TickEvent
from trading.core.interfaces import Calendar, InstrumentStore, MarketDataStore
from trading.core.models import InstrumentRecord, StoredBar, TradingSession
from trading.core.types import BarDataset, InstrumentId, Timeframe
from trading.hub.bar_builder import MINUTE_BARS, ClosedBar
from trading.hub.hub import MarketDataHub
from trading.hub.journal import BATCH_WAIT, FileJournal, JournalError
from trading.instruments.chain import listed_on
from trading.storage.parquet import ParquetMarketDataStore
from trading.storage.sqlite import SqliteInstrumentStore, StorageError

REPOSITORY = Path(__file__).resolve().parents[3]
# Derivatives keep the hours of their cash exchange (the calendar files cover both).
SESSION_EXCHANGE = {"NSE": "NSE", "NFO": "NSE", "BSE": "BSE", "BFO": "BSE"}
_CHUNK = 500  # underlyings per query


class CompactError(SafeMessageError):
    """The day cannot be compacted. Messages hold counts and names, never prices."""


@dataclass(frozen=True, slots=True)
class Report:
    ticks: int  # stored
    unstorable_ticks: int  # with a price that is not a number
    bars: int  # stored
    bars_in_gaps: int  # overlapping a time the process was down
    bars_unfinished: int  # not shown by the journal to be complete
    late_ticks: int  # in the store, in no bar
    out_of_session_ticks: int
    bad_price_ticks: int
    ticks_replaced: int  # rows the written partitions held before
    bars_replaced: int


def _storable(tick: TickEvent) -> bool:
    return all(p is None or p.is_finite() for p in (tick.price, tick.bid, tick.ask))


def _ticks(journal: FileJournal, day: date) -> Iterator[TickEvent]:
    return (event for event in journal.replay(day) if isinstance(event, TickEvent))


def _clock(start: datetime, failures: list[BaseException]) -> SimClock:
    return SimClock(
        start, lambda _source, error, _due: failures.append(error), lambda: bool(failures),
        lambda: None,
    )


def _build(
    journal: FileJournal,
    day: date,
    sessions: Mapping[InstrumentId, TradingSession | None],
    grace: timedelta,
) -> tuple[list[ClosedBar], datetime, MarketDataHub]:
    """The bars of the day's ticks, and when the last tick arrived."""
    first = next(_ticks(journal, day))
    failures: list[BaseException] = []
    clock = _clock(first.recv_ts, failures)
    settings = HubConfig(bar_grace_ms=grace // timedelta(milliseconds=1))
    closed: list[ClosedBar] = []
    hub = MarketDataHub(
        clock,
        InProcessEventBus(lambda _fault: None),  # nothing is subscribed, nothing dispatched
        settings,
        lambda i, _day: sessions[i],
        on_closed=closed.append,
    )
    heard = first.recv_ts
    for tick in _ticks(journal, day):
        clock.advance_to(max(clock.now(), tick.recv_ts))
        hub.on_tick(tick)
        # A tick received on a later day says nothing about how long this day was heard.
        if tick.recv_ts.astimezone(EXCHANGE_TZ).date() == day:
            heard = max(heard, tick.recv_ts)
    closes = [s.close for s in sessions.values() if s is not None]
    clock.advance_to(max([clock.now(), *(close + grace for close in closes)]))
    if failures:
        raise CompactError(f"a bar timer failed: {type(failures[0]).__name__}")
    return closed, heard, hub


def compact(
    journal: FileJournal,
    day: date,
    instruments: Mapping[InstrumentId, InstrumentRecord],
    calendar: Calendar,
    store: MarketDataStore,
    *,
    grace: timedelta,
    allow_shrink: bool = False,
) -> Report:
    """Store the day's ticks and 1m bars. Writes nothing if the journal cannot all be used."""
    found: set[InstrumentId] = set()
    total = storable = 0
    for tick in _ticks(journal, day):
        found.add(tick.instrument_id)
        total += 1
        storable += _storable(tick)
    if not found:
        raise CompactError(f"no ticks are journaled for {day}")
    unknown = sum(1 for i in found if i not in instruments)
    if unknown:
        raise CompactError(f"{unknown} journaled instrument(s) are not in the reference database")
    sessions: dict[InstrumentId, TradingSession] = {}
    for instrument_id in found:
        exchange = instruments[instrument_id].exchange
        if exchange not in SESSION_EXCHANGE:
            raise CompactError(f"no session hours are known for exchange {exchange}")
        session = calendar.session(SESSION_EXCHANGE[exchange], day)
        if session is None:
            raise CompactError(
                f"ticks are journaled for {day}, but the calendar has no session for "
                f"{SESSION_EXCHANGE[exchange]} that day"
            )
        sessions[instrument_id] = session

    closed, heard, hub = _build(journal, day, sessions, grace)
    stopped = journal.clean_stop(day)
    if stopped is not None:
        heard = max(heard, stopped)
    gaps = journal.gaps(day)
    complete_to = heard - BATCH_WAIT - grace
    bars: list[StoredBar] = []
    in_gaps = unfinished = 0
    for item in closed:
        bar = item.bar
        if any(bar.start_ts < back and bar.end_ts > down for down, back in gaps):
            in_gaps += 1
        elif bar.end_ts > complete_to:
            unfinished += 1
        else:
            bars.append(StoredBar(bar, item.sources))

    stored_ticks = store.write_ticks(
        day,
        (t for t in _ticks(journal, day) if _storable(t)),
        instruments,
        allow_shrink=allow_shrink,
    )
    try:
        stored_bars = store.write_bars(
            BarDataset.BUILT, day, bars, instruments, allow_shrink=allow_shrink
        )
    except StorageError as error:
        raise CompactError(f"ticks written, bars not, run again: {error}") from None

    ticks_stored = sum(1 for _ in store.read_ticks(day, found))
    bars_stored = sum(
        1 for _ in store.read_bars(BarDataset.BUILT, day, found, Timeframe(MINUTE_BARS))
    )
    if (ticks_stored, bars_stored) != (storable, len(bars)):
        raise CompactError(
            f"row counts differ: ticks {storable} journaled, {ticks_stored} stored; "
            f"bars {len(bars)} built, {bars_stored} stored"
        )
    return Report(
        ticks=storable,
        unstorable_ticks=total - storable,
        bars=len(bars),
        bars_in_gaps=in_gaps,
        bars_unfinished=unfinished,
        late_ticks=hub.late_ticks,
        out_of_session_ticks=hub.out_of_session_ticks,
        bad_price_ticks=hub.bad_price_ticks,
        ticks_replaced=stored_ticks.replaced,
        bars_replaced=stored_bars.replaced,
    )


def _instruments(store: InstrumentStore, names: Sequence[str], day: date) -> dict[
    InstrumentId, InstrumentRecord
]:
    """The version of each instrument that was listed on the day, from the latest snapshot."""
    found: dict[InstrumentId, InstrumentRecord] = {}
    for start in range(0, len(names), _CHUNK):
        for record in store.load(None, names[start : start + _CHUNK]).records:
            if listed_on(record, day):
                found[record.instrument_id] = record
    return found


def _show(report: Report) -> None:
    print(
        f"ticks: {report.ticks} stored, {report.ticks_replaced} replaced, "
        f"{report.unstorable_ticks} left out (price not a number)"
    )
    print(f"1m bars: {report.bars} stored, {report.bars_replaced} replaced")
    print(f"bars left out: {report.bars_in_gaps} in a time the process was down, "
          f"{report.bars_unfinished} not shown to be complete")
    print(f"ticks in no bar: {report.late_ticks} late, "
          f"{report.out_of_session_ticks} outside the session, "
          f"{report.bad_price_ticks} with no usable price")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m trading.tools.compact_eod")
    parser.add_argument("--journal", type=Path, required=True, help="the journal folder")
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    parser.add_argument("--config", type=Path, help="a run config, for the storage paths")
    parser.add_argument(
        "--allow-shrink", action="store_true", help="replace data even with fewer rows"
    )
    args = parser.parse_args(argv)
    try:
        storage, hub, calendar_dir = StorageConfig(), HubConfig(), "config/calendars"
        if args.config is not None:
            config = load_config(args.config)
            storage, hub, calendar_dir = config.storage, config.hub, config.calendar_dir
        reference = SqliteInstrumentStore(REPOSITORY / storage.reference_db, read_only=True)
        # The journal is only read here: its clock, used to time writes, never moves.
        unused = _clock(datetime.combine(args.day, time(), EXCHANGE_TZ), [])
        report = compact(
            FileJournal(REPOSITORY / args.journal, unused),
            args.day,
            _instruments(reference, reference.underlyings(), args.day),
            load_calendar(REPOSITORY / calendar_dir),
            ParquetMarketDataStore(REPOSITORY / storage.market_data),
            grace=timedelta(milliseconds=hub.bar_grace_ms),
            allow_shrink=args.allow_shrink,
        )
    except (CompactError, ConfigError, CalendarError, JournalError, StorageError) as error:
        print(f"error: {error}")
        if "allow_shrink" in str(error):
            print("to replace it with fewer rows, run again with --allow-shrink")
        return 1
    _show(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
