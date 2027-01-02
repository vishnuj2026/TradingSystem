"""Parquet market data store (task card P2-4). All rows are made up; temporary folders only."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from tests.test_history_parser import Tree, row
from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent, TickEvent
from trading.core.models import InstrumentRecord, StoredBar, WriteCounts
from trading.core.types import (
    BarDataset,
    BrokerName,
    InstrumentId,
    InstrumentKind,
    OptionType,
    Timeframe,
)
from trading.storage import parquet as parquet_module
from trading.storage.parquet import ParquetMarketDataStore
from trading.storage.sqlite import StorageError

DAY = date(2031, 1, 6)
NEXT_DAY = date(2031, 1, 7)
EXPIRY = date(2031, 1, 30)
M1 = Timeframe("1m")
BUILT, HISTORY = BarDataset.BUILT, BarDataset.BROKER_HISTORY
ONE, TWO = BrokerName("alpha"), BrokerName("beta")


def record(
    name: str,
    underlying: str | None = "AAA",
    kind: InstrumentKind = InstrumentKind.EQ,
    *,
    expiry: date | None = None,
    strike: str | None = None,
    opt: OptionType | None = None,
    exchange: str = "NSE",
) -> InstrumentRecord:
    return InstrumentRecord(
        instrument_id=InstrumentId(name),
        kind=kind,
        exchange=exchange,
        underlying=underlying,
        expiry=expiry,
        strike=None if strike is None else Decimal(strike),
        opt_type=opt,
        isin=None,
        lot_size=1,
        tick_size=Decimal("0.05"),
        valid_from=date(2030, 1, 1),
        valid_to=None,
        brokers=(),
    )


SPOT = record("SPOT", kind=InstrumentKind.IDX)
FUT = record("FUT", kind=InstrumentKind.FUT, expiry=EXPIRY, exchange="NFO")
CALL = record(
    "CALL", kind=InstrumentKind.OPT, expiry=EXPIRY, strike="102.5", opt=OptionType.CE,
    exchange="NFO",
)
OTHER = record("OTHER", "M&M NEW")
INSTRUMENTS = {r.instrument_id: r for r in (SPOT, FUT, CALL, OTHER)}


def at(minute: int, second: float = 0, day: date = DAY) -> datetime:
    return datetime(day.year, day.month, day.day, 9, 15, tzinfo=EXCHANGE_TZ) + timedelta(
        minutes=minute, seconds=second
    )


def bar(
    instrument: InstrumentRecord = SPOT,
    minute: int = 0,
    *,
    sources: tuple[BrokerName, ...] = (ONE,),
    day: date = DAY,
    **changes: Any,
) -> StoredBar:
    start = at(minute, day=day)
    end = start + timedelta(minutes=1)
    made = BarEvent(
        ts=end,
        instrument_id=instrument.instrument_id,
        timeframe=M1,
        open=Decimal("100.05"),
        high=Decimal("101.5"),
        low=Decimal("99.25"),
        close=Decimal("100.75"),
        volume=7,
        start_ts=start,
        end_ts=end,
        source=sources[-1] if sources else None,
    )
    return StoredBar(dataclasses.replace(made, **changes), frozenset(sources))


def tick(
    instrument: InstrumentRecord = SPOT, second: float = 1, source: BrokerName = ONE, **changes: Any
) -> TickEvent:
    made = TickEvent(
        ts=at(0, second),
        instrument_id=instrument.instrument_id,
        price=Decimal("100.05"),
        volume_delta=3,
        recv_ts=at(0, second + 0.000001),
        source=source,
    )
    return dataclasses.replace(made, **changes)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "market"


@pytest.fixture
def store(root: Path) -> ParquetMarketDataStore:
    return ParquetMarketDataStore(root)


def ids(*records: InstrumentRecord) -> list[InstrumentId]:
    return [r.instrument_id for r in records or tuple(INSTRUMENTS.values())]


def bars(
    store: ParquetMarketDataStore, dataset: BarDataset = BUILT, day: date = DAY
) -> list[StoredBar]:
    return list(store.read_bars(dataset, day, ids(), M1))


def files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


# --- Round trip ---------------------------------------------------------------------------


def test_bars_round_trip_exactly_by_end_time_then_instrument(
    store: ParquetMarketDataStore,
) -> None:
    full = bar(
        CALL, 0, sources=(ONE, TWO), volume=2**40, open_interest=9, last_bid=Decimal("100.70"),
        last_ask=Decimal("100.8025"), is_backfill=True,
    )
    written = [bar(SPOT, 1), full, bar(OTHER, 0), bar(FUT, 0)]

    store.write_bars(BUILT, DAY, written, INSTRUMENTS)

    assert bars(store) == [full, written[3], written[2], written[0]]  # CALL, FUT, OTHER; then SPOT
    assert bars(store)[0].bar.end_ts.utcoffset() == timedelta(hours=5, minutes=30)


def test_only_the_instruments_and_timeframe_asked_for_are_read(
    store: ParquetMarketDataStore,
) -> None:
    five = bar(SPOT, 0, timeframe=Timeframe("5m"))
    store.write_bars(BUILT, DAY, [bar(SPOT), bar(FUT), five], INSTRUMENTS)

    assert list(store.read_bars(BUILT, DAY, ids(SPOT), M1)) == [bar(SPOT)]
    assert list(store.read_bars(BUILT, DAY, ids(SPOT), Timeframe("5m"))) == [five]
    assert list(store.read_bars(BUILT, DAY, [], M1)) == []
    assert list(store.read_bars(BUILT, NEXT_DAY, ids(), M1)) == []
    assert list(store.read_bars(HISTORY, DAY, ids(), M1)) == []


def test_ticks_round_trip_in_the_order_they_were_written(store: ParquetMarketDataStore) -> None:
    full = tick(
        CALL, 5, cumulative_volume=10, bid=Decimal("100"), ask=Decimal("100.1"), bid_qty=1,
        ask_qty=2, open_interest=3,
    )
    written = [full, tick(SPOT, 2), tick(OTHER, 4), tick(CALL, 3), tick(SPOT, 1)]

    store.write_ticks(DAY, iter(written), INSTRUMENTS)

    assert list(store.read_ticks(DAY, ids())) == written
    assert list(store.read_ticks(DAY, ids(SPOT))) == [written[1], written[4]]
    assert list(store.read_ticks(NEXT_DAY, ids())) == []


def test_many_rows_are_written_in_bounded_batches(root: Path) -> None:
    store = ParquetMarketDataStore(root, batch_rows=10)
    written = [tick((SPOT, CALL)[n % 2], n / 10) for n in range(95)]

    store.write_ticks(DAY, iter(written), INSTRUMENTS)

    assert list(store.read_ticks(DAY, ids())) == written
    (first, *_) = (p for p in root.rglob("*.parquet"))
    assert pq.ParquetFile(first).metadata.num_row_groups > 1


def test_a_candle_converted_by_the_parser_keeps_both_its_stamps(
    store: ParquetMarketDataStore, tmp_path: Path
) -> None:
    tree = Tree(tmp_path / "tree")
    tree.save([row(DAY, "09:15")], DAY, DAY)
    (parsed,) = tree.read().days
    (candle,) = parsed.bars
    nifty = record(candle.instrument_id, "NIFTY", InstrumentKind.IDX)
    assert candle.source is not None
    stored = StoredBar(candle, frozenset({candle.source}))

    store.write_bars(HISTORY, DAY, [stored], {candle.instrument_id: nifty})

    (back,) = store.read_bars(HISTORY, DAY, [candle.instrument_id], M1)
    assert back == stored
    assert (back.bar.start_ts, back.bar.end_ts) == (at(0), at(1))


# --- Layout -------------------------------------------------------------------------------


def test_rows_are_partitioned_by_day_underlying_and_for_options_expiry(
    store: ParquetMarketDataStore, root: Path
) -> None:
    store.write_bars(BUILT, DAY, [bar(SPOT), bar(FUT), bar(CALL), bar(OTHER)], INSTRUMENTS)
    store.write_ticks(DAY, [tick(SPOT)], INSTRUMENTS)

    folders = {p.rsplit("/", 1)[0] for p in files(root) if p.endswith(".parquet")}

    day = f"trade_date={DAY}"
    assert folders == {
        f"bars/built/{day}/underlying=AAA",
        f"bars/built/{day}/underlying=AAA/expiry={EXPIRY}",
        f"bars/built/{day}/underlying=M%26M%20NEW",
        f"ticks/{day}/underlying=AAA",
    }
    (option,) = root.glob(f"bars/built/{day}/underlying=AAA/expiry=*/*.parquet")
    table = pq.ParquetFile(option).read()
    assert table.column("strike").to_pylist() == [Decimal("102.5")]
    assert table.column("opt_type").to_pylist() == ["CE"]
    assert str(table.schema.field("ts_start").type) == "timestamp[ns, tz=UTC]"
    assert str(table.schema.field("close").type) == "decimal128(18, 4)"


def test_the_two_datasets_do_not_overwrite_each_other(store: ParquetMarketDataStore) -> None:
    ours, theirs = bar(volume=1), bar(volume=2)

    store.write_bars(BUILT, DAY, [ours], INSTRUMENTS)
    store.write_bars(HISTORY, DAY, [theirs], INSTRUMENTS)

    assert (bars(store), bars(store, HISTORY)) == ([ours], [theirs])


def test_a_second_write_replaces_its_partitions_and_leaves_the_others(
    store: ParquetMarketDataStore, root: Path
) -> None:
    store.write_bars(BUILT, DAY, [bar(SPOT, 0), bar(SPOT, 1), bar(CALL), bar(OTHER)], INSTRUMENTS)

    store.write_bars(BUILT, DAY, [bar(SPOT, 2)], INSTRUMENTS, allow_shrink=True)

    assert bars(store) == [bar(CALL), bar(OTHER), bar(SPOT, 2)]
    assert len([p for p in files(root) if p.endswith(".parquet")]) == 3  # no old file stays


def test_trade_dates_lists_the_days_with_bars_of_the_dataset(
    store: ParquetMarketDataStore,
) -> None:
    assert list(store.trade_dates(BUILT)) == []
    store.write_bars(BUILT, NEXT_DAY, [bar(day=NEXT_DAY)], INSTRUMENTS)
    store.write_bars(BUILT, DAY, [bar()], INSTRUMENTS)
    store.write_bars(HISTORY, date(2031, 1, 8), [bar(day=date(2031, 1, 8))], INSTRUMENTS)
    store.write_bars(BUILT, date(2031, 1, 9), [], INSTRUMENTS)

    assert list(store.trade_dates(BUILT)) == [DAY, NEXT_DAY]


def test_the_option_history_is_kept_apart_listed_and_purged(
    store: ParquetMarketDataStore,
) -> None:
    options = BarDataset.OPTION_HISTORY
    ours, theirs = bar(CALL, volume=1), bar(CALL, volume=2, sources=(TWO,))
    store.write_bars(HISTORY, DAY, [ours], INSTRUMENTS)
    store.write_bars(options, DAY, [theirs], INSTRUMENTS)

    assert (bars(store, HISTORY), bars(store, options)) == ([ours], [theirs])
    assert list(store.trade_dates(options)) == [DAY]
    assert store.purge_source(TWO) == 1
    assert (bars(store, HISTORY), bars(store, options)) == ([ours], [])


# --- Refusals -----------------------------------------------------------------------------

NAIVE = datetime(2031, 1, 6, 9, 15)
BAD_BARS: dict[str, StoredBar] = {
    "no source": bar(sources=()),
    "no bar.source": bar(source=None),
    "bar.source not among the sources": bar(source=TWO),
    "naive start": bar(start_ts=NAIVE),
    "naive end": bar(end_ts=NAIVE + timedelta(minutes=1)),
    "ts is not the end": bar(ts=at(2)),
    "too many decimals": bar(close=Decimal("100.00001")),
    "too large": bar(high=Decimal("1e14")),
    "not a number": bar(low=Decimal("NaN")),
    "volume too large": bar(volume=2**63),
    "volume below zero": bar(volume=-1),
    "another day": bar(day=NEXT_DAY),
    "unknown instrument": bar(record("NOBODY")),
}


@pytest.mark.parametrize("case", BAD_BARS)
def test_a_bar_that_cannot_be_stored_refuses_the_whole_write(
    store: ParquetMarketDataStore, root: Path, case: str
) -> None:
    store.write_bars(BUILT, DAY, [bar(minute=3)], INSTRUMENTS)
    before = files(root)

    with pytest.raises(StorageError):
        store.write_bars(BUILT, DAY, [bar(OTHER), BAD_BARS[case]], INSTRUMENTS)

    assert files(root) == before


@pytest.mark.parametrize(
    "bad",
    [
        tick(price=Decimal("1.00001")),
        tick(bid=Decimal("Infinity")),
        tick(source=BrokerName("")),
        tick(recv_ts=NAIVE),
        tick(volume_delta=-1),
        tick(ts=at(0, day=NEXT_DAY)),
        tick(record("NOBODY")),
    ],
    ids=["decimals", "infinite", "no source", "naive", "negative", "another day", "unknown"],
)
def test_a_tick_that_cannot_be_stored_refuses_the_whole_write(root: Path, bad: TickEvent) -> None:
    store = ParquetMarketDataStore(root, batch_rows=1)  # the good tick reaches a file first

    with pytest.raises(StorageError):
        store.write_ticks(DAY, [tick(), bad], INSTRUMENTS)

    assert files(root) == {}


def test_an_instrument_without_an_underlying_is_refused(store: ParquetMarketDataStore) -> None:
    lone = record("LONE", None)

    with pytest.raises(StorageError):
        store.write_bars(BUILT, DAY, [bar(lone)], {lone.instrument_id: lone})


def test_the_same_bar_twice_is_refused(store: ParquetMarketDataStore, root: Path) -> None:
    with pytest.raises(StorageError):
        store.write_bars(BUILT, DAY, [bar(), bar(volume=1)], INSTRUMENTS)

    assert files(root) == {}


# --- Failure half way ---------------------------------------------------------------------


@pytest.mark.parametrize("step", ["second file", "manifest"])
def test_a_failure_half_way_leaves_the_earlier_files_as_they_were(
    store: ParquetMarketDataStore, root: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    store.write_bars(BUILT, DAY, [bar(SPOT), bar(OTHER)], INSTRUMENTS)
    before = files(root)
    real = parquet_module._sync
    calls: list[Path] = []

    def failing(path: Path) -> None:
        calls.append(path)
        if len(calls) == (2 if step == "second file" else 3):  # two data files, then the manifest
            raise OSError("disk full")
        real(path)

    monkeypatch.setattr(parquet_module, "_sync", failing)

    with pytest.raises(StorageError):
        store.write_bars(BUILT, DAY, [bar(SPOT, 1), bar(OTHER, 1)], INSTRUMENTS)

    assert files(root) == before
    assert bars(store) == [bar(OTHER), bar(SPOT)]


def test_a_failing_source_of_ticks_writes_nothing(root: Path) -> None:
    store = ParquetMarketDataStore(root, batch_rows=1)

    def broken() -> Iterator[TickEvent]:
        yield tick()
        raise RuntimeError("stop")

    with pytest.raises(RuntimeError, match="stop"):
        store.write_ticks(DAY, broken(), INSTRUMENTS)

    assert files(root) == {}


def test_a_damaged_file_is_a_storage_error(store: ParquetMarketDataStore, root: Path) -> None:
    store.write_bars(BUILT, DAY, [bar()], INSTRUMENTS)
    (path,) = root.rglob("*.parquet")
    path.write_bytes(b"not parquet")

    with pytest.raises(StorageError):
        bars(store)


# --- Purge --------------------------------------------------------------------------------


def test_a_purge_removes_every_row_that_includes_the_source_and_nothing_else(
    store: ParquetMarketDataStore, root: Path
) -> None:
    keep = bar(SPOT, 0)
    store.write_bars(
        BUILT, DAY, [keep, bar(SPOT, 1, sources=(TWO, ONE)), bar(OTHER, sources=(TWO,))],
        INSTRUMENTS,
    )
    store.write_bars(HISTORY, DAY, [bar(CALL, sources=(TWO,))], INSTRUMENTS)
    store.write_ticks(DAY, [tick(second=1), tick(second=2, source=TWO), tick(second=3)],
                      INSTRUMENTS)
    orphan = root / "bars" / "built" / f"trade_date={DAY}" / "underlying=AAA" / "bars-dead.parquet"
    orphan.write_bytes(b"left by a crashed write")

    removed = store.purge_source(TWO)

    assert removed == 4
    assert bars(store) == [keep]
    assert bars(store, HISTORY) == []
    assert list(store.trade_dates(HISTORY)) == []
    assert list(store.read_ticks(DAY, ids())) == [tick(second=1), tick(second=3)]
    assert not orphan.exists()
    for path in root.rglob("*.parquet"):
        table = pq.ParquetFile(path).read()
        column = "sources" if "sources" in table.column_names else "source"
        assert "beta" not in str(table.column(column).to_pylist())
    assert store.purge_source(TWO) == 0


# --- A write that would lose rows ------------------------------------------------------------


def test_a_write_says_how_many_rows_it_replaced(store: ParquetMarketDataStore) -> None:
    first = store.write_bars(BUILT, DAY, [bar(SPOT, 0), bar(OTHER, 0)], INSTRUMENTS)
    again = store.write_bars(BUILT, DAY, [bar(SPOT, 0), bar(SPOT, 1)], INSTRUMENTS)
    ticks = store.write_ticks(DAY, [tick(SPOT, 1)], INSTRUMENTS)

    assert first == WriteCounts(replaced=0, written=2)
    assert again == WriteCounts(replaced=1, written=2)  # only the partition written to
    assert ticks == WriteCounts(replaced=0, written=1)


def test_a_partition_is_never_made_smaller_without_being_asked(
    store: ParquetMarketDataStore, root: Path
) -> None:
    store.write_bars(BUILT, DAY, [bar(SPOT, 0), bar(SPOT, 1), bar(CALL, 0)], INSTRUMENTS)
    store.write_ticks(DAY, [tick(SPOT, 1), tick(SPOT, 2)], INSTRUMENTS)
    before = files(root)

    # The option's partition grows, the index's shrinks: nothing at all is changed.
    smaller = [bar(SPOT, 0), bar(CALL, 0), bar(CALL, 1)]
    with pytest.raises(StorageError, match="from 2 to 1 rows.*allow_shrink"):
        store.write_bars(BUILT, DAY, smaller, INSTRUMENTS)
    with pytest.raises(StorageError, match="from 2 to 1 rows"):
        store.write_ticks(DAY, [tick(SPOT, 1)], INSTRUMENTS)
    assert files(root) == before

    counts = store.write_bars(BUILT, DAY, smaller, INSTRUMENTS, allow_shrink=True)
    assert counts == WriteCounts(replaced=3, written=3)
    assert store.write_ticks(DAY, [tick(SPOT, 1)], INSTRUMENTS, allow_shrink=True) == WriteCounts(
        replaced=2, written=1
    )
    assert len(bars(store)) == 3


# --- One writer -------------------------------------------------------------------------------


def test_a_second_writer_is_refused_while_the_lock_is_there(
    store: ParquetMarketDataStore, root: Path
) -> None:
    store.write_bars(BUILT, DAY, [bar(SPOT)], INSTRUMENTS)
    assert not (root / "writer.lock").exists()  # released after a write
    (root / "writer.lock").write_bytes(b"")  # left by a writer that was killed
    before = files(root)

    for write in (
        lambda: store.write_bars(BUILT, DAY, [bar(SPOT), bar(SPOT, 1)], INSTRUMENTS),
        lambda: store.write_ticks(DAY, [tick()], INSTRUMENTS),
        lambda: store.purge_source(ONE),
    ):
        with pytest.raises(StorageError, match="remove .*writer.lock by hand"):
            write()
    assert files(root) == before  # a lock that is not ours stays
    assert bars(store) == [bar(SPOT)]  # reading takes no lock


def test_the_lock_is_released_when_a_write_fails(
    store: ParquetMarketDataStore, root: Path
) -> None:
    store.write_ticks(DAY, [tick(SPOT, 1), tick(SPOT, 2)], INSTRUMENTS)
    with pytest.raises(StorageError, match="rows"):
        store.write_ticks(DAY, [tick(SPOT, 1)], INSTRUMENTS)
    assert not (root / "writer.lock").exists()
