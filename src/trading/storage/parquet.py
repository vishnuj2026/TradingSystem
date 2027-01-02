"""Ticks and 1m bars as Parquet files (spec 5.14, card P2-4).

    <root>/ticks/trade_date=D/underlying=U[/expiry=E]/ticks-<random>.parquet
    <root>/bars/<dataset>/trade_date=D/underlying=U[/expiry=E]/bars-<random>.parquet
    <root>/.../trade_date=D/manifest.json

Only options have the expiry folder. A day's manifest names the files that hold its data, and
nothing else is read. A write makes new files, forces them to disk and then replaces the manifest
in one step, so a failure leaves the day as it was. Files the manifest does not name are deleted by
the next write of that day. A write that would leave a partition with fewer rows is refused unless
the caller allows it.

There is one writer at a time: `<root>/writer.lock` exists while a write or a purge runs. A writer
that is killed leaves it behind, and it is removed by hand. Reading takes no lock.

A value that does not fit its column is refused, never rounded, and a refused row refuses the whole
write. Messages name the field or the file, never a value.
"""

from __future__ import annotations

import heapq
import json
import logging
import os
import shutil
import uuid
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, date, datetime, timedelta
from decimal import Context, Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pyarrow as pa
import pyarrow.parquet as pq

from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent, TickEvent
from trading.core.interfaces import MarketDataStore
from trading.core.models import InstrumentRecord, StoredBar, WriteCounts
from trading.core.types import BarDataset, BrokerName, InstrumentId, InstrumentKind, Timeframe
from trading.storage.sqlite import StorageError

_BATCH_ROWS = 50_000  # held in memory at once, over all partitions
_MANIFEST = "manifest.json"
_LOCK = "writer.lock"
_DAY_PREFIX = "trade_date="
_PRICE_STEP = Decimal("0.0001")
_PRICE_LIMIT = Decimal(10) ** 14
_EXACT = Context(prec=50)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)

_PRICE = pa.decimal128(18, 4)
_TIME = pa.timestamp("ns", tz="UTC")
_CONTRACT = [
    ("instrument_id", pa.string()),
    ("underlying", pa.string()),
    ("expiry", pa.date32()),
    ("strike", _PRICE),
    ("opt_type", pa.string()),
]
_TICKS = pa.schema(
    [
        ("seq", pa.int64()),
        *_CONTRACT,
        ("ts", _TIME),
        ("recv_ts", _TIME),
        ("price", _PRICE),
        ("volume_delta", pa.int64()),
        ("cumulative_volume", pa.int64()),
        ("bid", _PRICE),
        ("ask", _PRICE),
        ("bid_qty", pa.int64()),
        ("ask_qty", pa.int64()),
        ("open_interest", pa.int64()),
        ("source", pa.string()),
    ]
)
_BARS = pa.schema(
    [
        *_CONTRACT,
        ("timeframe", pa.string()),
        ("ts_start", _TIME),
        ("ts_end", _TIME),
        ("open", _PRICE),
        ("high", _PRICE),
        ("low", _PRICE),
        ("close", _PRICE),
        ("volume", pa.int64()),
        ("open_interest", pa.int64()),
        ("last_bid", _PRICE),
        ("last_ask", _PRICE),
        ("source", pa.string()),
        ("sources", pa.list_(pa.string())),
        ("is_backfill", pa.bool_()),
    ]
)

_log = logging.getLogger(__name__)

Row = dict[str, Any]
Instruments = Mapping[InstrumentId, InstrumentRecord]


class ParquetMarketDataStore(MarketDataStore):
    def __init__(self, root: Path, *, batch_rows: int = _BATCH_ROWS) -> None:
        self._root = root
        self._batch_rows = batch_rows

    # --- Writing ----------------------------------------------------------------------------

    def write_bars(
        self,
        dataset: BarDataset,
        trade_date: date,
        bars: Sequence[StoredBar],
        instruments: Instruments,
        *,
        allow_shrink: bool = False,
    ) -> WriteCounts:
        rows = _bar_rows(trade_date, bars, instruments)
        with self._one_writer():
            day = self._bar_day(dataset, trade_date)
            return self._write(day, "bars", _BARS, rows, allow_shrink)

    def write_ticks(
        self,
        trade_date: date,
        ticks: Iterable[TickEvent],
        instruments: Instruments,
        *,
        allow_shrink: bool = False,
    ) -> WriteCounts:
        rows = (
            _tick_row(seq, trade_date, tick, instruments) for seq, tick in enumerate(ticks)
        )
        with self._one_writer():
            return self._write(self._tick_day(trade_date), "ticks", _TICKS, rows, allow_shrink)

    @contextmanager
    def _one_writer(self) -> Iterator[None]:
        lock = self._root / _LOCK
        with _storage_errors(self._root):
            self._root.mkdir(parents=True, exist_ok=True)
            try:
                lock.open("xb").close()  # fails if it exists
            except FileExistsError:
                raise StorageError(
                    "another writer holds the market data, or one was killed. If none is running, "
                    f"remove {lock} by hand"
                ) from None
        try:
            yield
        finally:
            with _storage_errors(self._root):
                lock.unlink(missing_ok=True)

    def _write(
        self,
        day: Path,
        stem: str,
        schema: pa.Schema,
        rows: Iterable[tuple[str, Row]],
        allow_shrink: bool,
    ) -> WriteCounts:
        manifest = _manifest(day)
        written: dict[str, Path] = {}
        writers: dict[str, pq.ParquetWriter] = {}
        held: dict[str, list[Row]] = {}
        sizes: dict[str, int] = {}
        count = replaced = 0

        def flush() -> None:
            for partition, kept in held.items():
                if partition not in writers:
                    path = day / partition / f"{stem}-{uuid.uuid4().hex}.parquet"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    written[partition] = path
                    writers[partition] = pq.ParquetWriter(path, schema)
                writers[partition].write_table(pa.Table.from_pylist(kept, schema=schema))
            held.clear()

        try:
            with _storage_errors(day):
                for partition, row in rows:
                    held.setdefault(partition, []).append(row)
                    sizes[partition] = sizes.get(partition, 0) + 1
                    count += 1
                    if count % self._batch_rows == 0:
                        flush()
                flush()
                for partition, writer in writers.items():
                    writer.close()
                    _sync(written[partition])
                # Every partition is looked at before any of them changes.
                for partition, size in sizes.items():
                    if partition not in manifest:
                        continue
                    held_now = pq.read_metadata(day / partition / manifest[partition]).num_rows
                    if size < held_now and not allow_shrink:
                        raise StorageError(
                            f"{day.name} {partition} would go from {held_now} to {size} rows; "
                            "nothing was written (allow_shrink replaces it anyway)"
                        )
                    replaced += held_now
                if written:
                    for partition, path in written.items():
                        manifest[partition] = path.name
                    _commit(day, manifest)
        except BaseException:
            for writer in writers.values():
                with suppress(OSError, pa.ArrowException):  # the first error is the one to report
                    writer.close()
            for path in written.values():
                path.unlink(missing_ok=True)
            _remove_empty(day)
            raise
        if written:
            _sweep(day, manifest, strict=False)
        return WriteCounts(replaced=replaced, written=count)

    # --- Reading ----------------------------------------------------------------------------

    def read_bars(
        self,
        dataset: BarDataset,
        trade_date: date,
        instrument_ids: Collection[InstrumentId],
        timeframe: Timeframe,
    ) -> Iterator[StoredBar]:
        found: list[StoredBar] = []
        wanted = frozenset(instrument_ids)
        for path in _data_files(self._bar_day(dataset, trade_date)):
            for row in _rows(path):
                if row["instrument_id"] in wanted and row["timeframe"] == timeframe:
                    found.append(_stored_bar(row))
        yield from sorted(found, key=lambda s: (s.bar.end_ts, s.bar.instrument_id))

    def read_ticks(
        self, trade_date: date, instrument_ids: Collection[InstrumentId]
    ) -> Iterator[TickEvent]:
        wanted = frozenset(instrument_ids)
        streams = [
            (row for row in _rows(path) if row["instrument_id"] in wanted)
            for path in _data_files(self._tick_day(trade_date))
        ]
        for row in heapq.merge(*streams, key=lambda r: r["seq"]):
            yield _tick(row)

    def trade_dates(self, dataset: BarDataset) -> Sequence[date]:
        found = []
        for day in (self._root / "bars" / dataset.value).glob(f"{_DAY_PREFIX}*"):
            if _manifest(day):
                found.append(date.fromisoformat(day.name.removeprefix(_DAY_PREFIX)))
        return tuple(sorted(found))

    # --- Purge ------------------------------------------------------------------------------

    def purge_source(self, source: BrokerName) -> int:
        removed = 0
        tables = [self._root / "ticks", *(self._root / "bars" / d.value for d in BarDataset)]
        with self._one_writer():
            for table in tables:
                for day in sorted(table.glob(f"{_DAY_PREFIX}*")):
                    removed += self._purge_day(day, source)
        return removed

    def _purge_day(self, day: Path, source: BrokerName) -> int:
        manifest = _manifest(day)
        kept_files: dict[str, str] = {}
        removed = 0
        with _storage_errors(day):
            for partition, name in manifest.items():
                with pq.ParquetFile(day / partition / name) as file:
                    table = file.read()
                if "sources" in table.column_names:
                    keep = [source not in row for row in table.column("sources").to_pylist()]
                else:
                    keep = [row != source for row in table.column("source").to_pylist()]
                if all(keep):
                    kept_files[partition] = name
                    continue
                removed += keep.count(False)
                if any(keep):
                    path = day / partition / f"{name.split('-')[0]}-{uuid.uuid4().hex}.parquet"
                    pq.write_table(table.filter(pa.array(keep)), path)
                    _sync(path)
                    kept_files[partition] = path.name
            if removed:
                _commit(day, kept_files)
        # Also when nothing was removed: a file left by a crashed write may hold the source.
        _sweep(day, kept_files, strict=True)
        return removed

    def _bar_day(self, dataset: BarDataset, trade_date: date) -> Path:
        return self._root / "bars" / dataset.value / f"{_DAY_PREFIX}{trade_date.isoformat()}"

    def _tick_day(self, trade_date: date) -> Path:
        return self._root / "ticks" / f"{_DAY_PREFIX}{trade_date.isoformat()}"


# --- Tables of a report (card P5-6) ----------------------------------------------------------

_REPORT_TYPES = {
    "text": pa.string(),
    "date": pa.date32(),
    "time": pa.timestamp("us", tz=str(EXCHANGE_TZ)),
    "decimal": pa.decimal128(38, 10),
    "count": pa.int64(),
}


def write_table(
    path: Path, columns: Sequence[tuple[str, str]], rows: Sequence[Mapping[str, object]]
) -> None:
    """A table a report makes, each column a name and one of the kinds above. The same rows give
    the same bytes. A value that does not fit its column is refused, never rounded.
    """
    schema = pa.schema([(name, _REPORT_TYPES[kind]) for name, kind in columns])
    draft = path.with_name(f"{path.name}.tmp")
    with _storage_errors(path.parent):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            pq.write_table(pa.Table.from_pylist(list(rows), schema=schema), draft)
            _sync(draft)
            os.replace(draft, path)
        finally:
            draft.unlink(missing_ok=True)


# --- Files ----------------------------------------------------------------------------------


@contextmanager
def _storage_errors(where: Path) -> Iterator[None]:
    """A library or file error may quote data, so only its type is kept."""
    try:
        yield
    except (OSError, pa.ArrowException) as error:
        raise StorageError(f"market data in {where.name}: {type(error).__name__}") from None


def _sync(path: Path) -> None:
    with path.open("r+b") as handle:
        os.fsync(handle.fileno())


def _manifest(day: Path) -> dict[str, str]:
    path = day / _MANIFEST
    with _storage_errors(day):
        if not path.exists():
            return {}
        try:
            found = json.loads(path.read_bytes())["partitions"]
            return {str(partition): str(name) for partition, name in found.items()}
        except (ValueError, KeyError, TypeError, AttributeError):
            raise StorageError(f"the manifest of {day.name} cannot be read") from None


def _commit(day: Path, partitions: Mapping[str, str]) -> None:
    """The one step that changes what a day holds."""
    day.mkdir(parents=True, exist_ok=True)
    draft = day / f"{_MANIFEST}.tmp"
    draft.write_text(json.dumps({"partitions": partitions}, indent=1), encoding="utf-8")
    try:
        _sync(draft)
        os.replace(draft, day / _MANIFEST)
    finally:
        draft.unlink(missing_ok=True)


def _sweep(day: Path, manifest: Mapping[str, str], *, strict: bool) -> None:
    """Delete the files the manifest does not name. `strict` fails if one cannot be deleted."""
    named = {day / partition / name for partition, name in manifest.items()}
    if named:
        named.add(day / _MANIFEST)
    for path in [p for p in day.rglob("*") if p.is_file() and p not in named]:
        try:
            path.unlink()
        except OSError as error:
            if strict:
                raise StorageError(f"cannot delete {path.name}: {type(error).__name__}") from None
            _log.warning("an old market data file could not be deleted yet")
    _remove_empty(day)


def _remove_empty(day: Path) -> None:
    folders = sorted((p for p in day.rglob("*") if p.is_dir()), reverse=True)
    for folder in [*folders, day]:
        if folder.is_dir() and not any(folder.iterdir()):
            shutil.rmtree(folder, ignore_errors=True)


def _data_files(day: Path) -> list[Path]:
    return [day / partition / name for partition, name in sorted(_manifest(day).items())]


def _rows(path: Path) -> Iterator[Row]:
    with _storage_errors(path), pq.ParquetFile(path) as file:
        for batch in file.iter_batches():
            columns: dict[str, list[Any]] = {}
            for field, column in zip(batch.schema, batch.columns, strict=True):
                if pa.types.is_timestamp(field.type):
                    numbers = column.cast(pa.int64()).to_pylist()
                    columns[field.name] = [_datetime(n) for n in numbers]
                else:
                    columns[field.name] = column.to_pylist()
            for values in zip(*columns.values(), strict=True):
                yield dict(zip(columns, values, strict=True))


# --- Rows -----------------------------------------------------------------------------------


def _refuse(field: str) -> StorageError:
    return StorageError(f"a row cannot be stored: {field}")


def _price(value: Decimal | None, field: str) -> Decimal | None:
    if value is None:
        return None
    if not value.is_finite() or abs(value) >= _PRICE_LIMIT:
        raise _refuse(field)
    if value.quantize(_PRICE_STEP, context=_EXACT) != value:
        raise _refuse(field)
    return value


def _count(value: int | None, field: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 <= value < 2**63:
        raise _refuse(field)
    return value


def _nanoseconds(ts: datetime, field: str) -> int:
    if ts.utcoffset() is None:
        raise _refuse(field)
    return (ts - _EPOCH) // _MICROSECOND * 1000


def _datetime(nanoseconds: int) -> datetime:
    return (_EPOCH + nanoseconds // 1000 * _MICROSECOND).astimezone(EXCHANGE_TZ)


def _source(value: str | None) -> str:
    if not value:
        raise _refuse("source")
    return value


def _contract(instrument_id: InstrumentId, instruments: Instruments) -> tuple[str, Row]:
    """The partition of an instrument, and its columns. The id is never taken apart."""
    record = instruments.get(instrument_id)
    if record is None or record.instrument_id != instrument_id:
        raise _refuse("instrument")
    if not record.underlying:
        raise _refuse("underlying")
    partition = f"underlying={quote(record.underlying, safe='')}"
    if record.kind is InstrumentKind.OPT:
        if record.expiry is None:
            raise _refuse("expiry")
        partition = f"{partition}/expiry={record.expiry.isoformat()}"
    return partition, {
        "instrument_id": instrument_id,
        "underlying": record.underlying,
        "expiry": record.expiry,
        "strike": _price(record.strike, "strike"),
        "opt_type": None if record.opt_type is None else record.opt_type.value,
    }


def _on_day(ts: datetime, trade_date: date) -> None:
    if ts.astimezone(EXCHANGE_TZ).date() != trade_date:
        raise _refuse("not of the trade date")


def _bar_rows(
    trade_date: date, bars: Sequence[StoredBar], instruments: Instruments
) -> list[tuple[str, Row]]:
    """All checked before any file is touched: a day's bars are already in memory."""
    rows: list[tuple[str, Row]] = []
    seen: set[tuple[InstrumentId, Timeframe, int]] = set()
    for stored in bars:
        bar = stored.bar
        source = _source(bar.source)
        if source not in stored.sources or not all(stored.sources):
            raise _refuse("sources")
        start = _nanoseconds(bar.start_ts, "ts_start")
        end = _nanoseconds(bar.end_ts, "ts_end")
        if bar.ts != bar.end_ts or start >= end:
            raise _refuse("ts_end")
        _on_day(bar.start_ts, trade_date)
        key = (bar.instrument_id, bar.timeframe, start)
        if key in seen:
            raise _refuse("the same bar twice")
        seen.add(key)
        partition, row = _contract(bar.instrument_id, instruments)
        row |= {
            "timeframe": bar.timeframe,
            "ts_start": start,
            "ts_end": end,
            "open": _price(bar.open, "open"),
            "high": _price(bar.high, "high"),
            "low": _price(bar.low, "low"),
            "close": _price(bar.close, "close"),
            "volume": _count(bar.volume, "volume"),
            "open_interest": _count(bar.open_interest, "open_interest"),
            "last_bid": _price(bar.last_bid, "last_bid"),
            "last_ask": _price(bar.last_ask, "last_ask"),
            "source": source,
            "sources": sorted(stored.sources),
            "is_backfill": bar.is_backfill,
        }
        rows.append((partition, row))
    return rows


def _tick_row(
    seq: int, trade_date: date, tick: TickEvent, instruments: Instruments
) -> tuple[str, Row]:
    ts = _nanoseconds(tick.ts, "ts")
    received = _nanoseconds(tick.recv_ts, "recv_ts")
    _on_day(tick.ts, trade_date)
    partition, row = _contract(tick.instrument_id, instruments)
    row |= {
        "seq": seq,
        "ts": ts,
        "recv_ts": received,
        "price": _price(tick.price, "price"),
        "volume_delta": _count(tick.volume_delta, "volume_delta"),
        "cumulative_volume": _count(tick.cumulative_volume, "cumulative_volume"),
        "bid": _price(tick.bid, "bid"),
        "ask": _price(tick.ask, "ask"),
        "bid_qty": _count(tick.bid_qty, "bid_qty"),
        "ask_qty": _count(tick.ask_qty, "ask_qty"),
        "open_interest": _count(tick.open_interest, "open_interest"),
        "source": _source(tick.source),
    }
    return partition, row


def _stored_bar(row: Row) -> StoredBar:
    bar = BarEvent(
        ts=row["ts_end"],
        instrument_id=InstrumentId(row["instrument_id"]),
        timeframe=Timeframe(row["timeframe"]),
        open=row["open"],
        high=row["high"],
        low=row["low"],
        close=row["close"],
        volume=row["volume"],
        start_ts=row["ts_start"],
        end_ts=row["ts_end"],
        open_interest=row["open_interest"],
        last_bid=row["last_bid"],
        last_ask=row["last_ask"],
        source=BrokerName(row["source"]),
        is_backfill=row["is_backfill"],
    )
    return StoredBar(bar, frozenset(BrokerName(s) for s in row["sources"]))


def _tick(row: Row) -> TickEvent:
    return TickEvent(
        ts=row["ts"],
        instrument_id=InstrumentId(row["instrument_id"]),
        price=row["price"],
        volume_delta=row["volume_delta"],
        cumulative_volume=row["cumulative_volume"],
        bid=row["bid"],
        ask=row["ask"],
        bid_qty=row["bid_qty"],
        ask_qty=row["ask_qty"],
        open_interest=row["open_interest"],
        recv_ts=row["recv_ts"],
        source=BrokerName(row["source"]),
    )
