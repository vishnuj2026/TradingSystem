"""The SQLite databases: the shared instrument reference (spec 5.3 and 5.14), and the fills of one
storage namespace (card P5-5).

Instruments

Each version of an instrument is stored once and never edited. A save that changes an instrument,
also only its valid_to, adds a new version and marks the old one as replaced from that snapshot on.
A snapshot is the set of versions known when it was taken, so a later save never changes what an
earlier snapshot id returns. Nothing is deleted.

Decimals are stored as text, dates and times as ISO text, times in UTC.

The writer uses write-ahead logging, so a run can read while the daily refresh writes and sees the
last committed snapshot. The file has to be on a local disk.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from trading.core.clock import EXCHANGE_TZ
from trading.core.errors import SafeMessageError
from trading.core.events import FillEvent
from trading.core.interfaces import InstrumentStore
from trading.core.models import BrokerInstrument, InstrumentRecord, InstrumentSnapshot
from trading.core.types import (
    BrokerName,
    InstrumentId,
    InstrumentKind,
    Mode,
    OptionType,
    OrderStatus,
    OrderType,
    Side,
    StrategyId,
)

SCHEMA_VERSION = 2
FILLS_SCHEMA_VERSION = 107  # apart from the instrument database's, so neither opens the other
BUSY_TIMEOUT_S = 10.0  # how long a connection waits for another one's lock

_FILL_SCHEMA = (
    """CREATE TABLE fill (
        seq INTEGER PRIMARY KEY,
        mode TEXT NOT NULL,
        run_id TEXT NOT NULL,
        scope TEXT NOT NULL,
        broker TEXT NOT NULL,
        fill_id TEXT NOT NULL,
        ts TEXT NOT NULL,
        order_id TEXT NOT NULL,
        intent_id TEXT NOT NULL,
        strategy_id TEXT NOT NULL,
        instrument_id TEXT NOT NULL,
        side TEXT NOT NULL,
        quantity INTEGER NOT NULL,
        price TEXT NOT NULL,
        fees TEXT NOT NULL,
        UNIQUE (mode, scope, broker, fill_id)
    )""",
    """CREATE TABLE mark (
        mode TEXT NOT NULL,
        scope TEXT NOT NULL,
        day TEXT NOT NULL,
        instrument_id TEXT NOT NULL,
        price TEXT NOT NULL,
        PRIMARY KEY (mode, scope, day, instrument_id)
    )""",
    """CREATE TABLE settlement (
        seq INTEGER PRIMARY KEY,
        mode TEXT NOT NULL,
        run_id TEXT NOT NULL,
        scope TEXT NOT NULL,
        ts TEXT NOT NULL,
        instrument_id TEXT NOT NULL,
        broker TEXT NOT NULL,
        strategy_id TEXT NOT NULL,
        price TEXT NOT NULL,
        fees TEXT NOT NULL,
        UNIQUE (mode, scope, instrument_id, broker, strategy_id)
    )""",
    """CREATE TABLE kill_switch (
        mode TEXT NOT NULL,
        scope TEXT NOT NULL,
        ts TEXT NOT NULL,
        reason TEXT NOT NULL,
        triggered_by TEXT NOT NULL,
        PRIMARY KEY (mode, scope)
    )""",
    """CREATE TABLE kill_clear (
        seq INTEGER PRIMARY KEY,
        mode TEXT NOT NULL,
        scope TEXT NOT NULL,
        cleared_at TEXT NOT NULL,
        cleared_by TEXT NOT NULL,
        clear_reason TEXT NOT NULL,
        ts TEXT NOT NULL,
        reason TEXT NOT NULL,
        triggered_by TEXT NOT NULL
    )""",
    """CREATE TABLE lockout (
        mode TEXT NOT NULL,
        scope TEXT NOT NULL,
        day TEXT NOT NULL,
        strategy_id TEXT NOT NULL,
        ts TEXT NOT NULL,
        PRIMARY KEY (mode, scope, day, strategy_id)
    )""",
    """CREATE TABLE intent (
        mode TEXT NOT NULL,
        scope TEXT NOT NULL,
        intent_id TEXT NOT NULL,
        ts TEXT NOT NULL,
        PRIMARY KEY (mode, scope, intent_id)
    )""",
    """CREATE TABLE reduce_only (
        mode TEXT NOT NULL,
        scope TEXT NOT NULL,
        ts TEXT NOT NULL,
        reason TEXT NOT NULL,
        PRIMARY KEY (mode, scope)
    )""",
    """CREATE TABLE orders (
        mode TEXT NOT NULL,
        scope TEXT NOT NULL,
        run_id TEXT NOT NULL,
        client_tag TEXT NOT NULL,
        intent_id TEXT NOT NULL,
        intent_ts TEXT NOT NULL,
        strategy_id TEXT NOT NULL,
        broker TEXT NOT NULL,
        instrument_id TEXT NOT NULL,
        side TEXT NOT NULL,
        order_type TEXT NOT NULL,
        limit_price TEXT,
        lots INTEGER NOT NULL,
        quantity INTEGER NOT NULL,
        lot_size INTEGER NOT NULL,
        purpose TEXT NOT NULL,
        status TEXT NOT NULL,
        filled_qty INTEGER NOT NULL,
        broker_order_id TEXT,
        reason TEXT,
        created TEXT NOT NULL,
        updated TEXT NOT NULL,
        UNIQUE (mode, scope, client_tag)
    )""",
    """CREATE TABLE order_event (
        seq INTEGER PRIMARY KEY,
        mode TEXT NOT NULL,
        scope TEXT NOT NULL,
        run_id TEXT NOT NULL,
        client_tag TEXT NOT NULL,
        intent_id TEXT NOT NULL,
        intent_ts TEXT NOT NULL,
        strategy_id TEXT NOT NULL,
        broker TEXT NOT NULL,
        instrument_id TEXT NOT NULL,
        side TEXT NOT NULL,
        order_type TEXT NOT NULL,
        limit_price TEXT,
        lots INTEGER NOT NULL,
        quantity INTEGER NOT NULL,
        lot_size INTEGER NOT NULL,
        purpose TEXT NOT NULL,
        status TEXT NOT NULL,
        filled_qty INTEGER NOT NULL,
        broker_order_id TEXT,
        reason TEXT,
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    )""",
    """CREATE TABLE order_fill (
        mode TEXT NOT NULL,
        scope TEXT NOT NULL,
        broker TEXT NOT NULL,
        fill_id TEXT NOT NULL,
        client_tag TEXT NOT NULL,
        quantity INTEGER NOT NULL,
        PRIMARY KEY (mode, scope, broker, fill_id)
    )""",
)

_FINAL = (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED)

_SCHEMA = (
    """CREATE TABLE snapshot (
        seq INTEGER PRIMARY KEY,
        snapshot_id TEXT NOT NULL UNIQUE,
        taken_at TEXT NOT NULL
    )""",
    """CREATE TABLE instrument (
        row_id INTEGER PRIMARY KEY,
        instrument_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        exchange TEXT NOT NULL,
        underlying TEXT,
        expiry TEXT,
        strike TEXT,
        opt_type TEXT,
        isin TEXT,
        lot_size INTEGER NOT NULL,
        tick_size TEXT NOT NULL,
        valid_from TEXT NOT NULL,
        valid_to TEXT,
        added_seq INTEGER NOT NULL REFERENCES snapshot (seq),
        replaced_seq INTEGER REFERENCES snapshot (seq)
    )""",
    """CREATE TABLE broker_instrument (
        row_id INTEGER NOT NULL REFERENCES instrument (row_id),
        broker TEXT NOT NULL,
        exchange TEXT NOT NULL,
        broker_symbol TEXT NOT NULL,
        broker_token TEXT NOT NULL,
        lot_size INTEGER NOT NULL,
        tick_size TEXT NOT NULL,
        PRIMARY KEY (row_id, broker)
    )""",
    # One open version per instrument: current, and with no last date.
    "CREATE UNIQUE INDEX instrument_one_open ON instrument (instrument_id)"
    " WHERE replaced_seq IS NULL AND valid_to IS NULL",
    "CREATE INDEX instrument_underlying ON instrument (underlying)",
    "CREATE INDEX instrument_current ON instrument (replaced_seq, valid_to)",
)


class StorageError(SafeMessageError):
    """The database cannot be read or written. The message carries no data."""


class _Database:
    """One file with one schema, and one connection per call."""

    _schema: tuple[str, ...]
    _schema_version: int

    def __init__(
        self, path: Path, *, read_only: bool = False, busy_timeout: float = BUSY_TIMEOUT_S
    ) -> None:
        self._path = path
        self._read_only = read_only
        self._busy_timeout = busy_timeout

    @contextmanager
    def _transaction(self, *, write: bool) -> Iterator[sqlite3.Connection]:
        """One transaction on a checked schema. Anything that fails is rolled back."""
        try:
            if self._read_only:
                uri = f"{self._path.resolve().as_uri()}?mode=ro"
                db = sqlite3.connect(
                    uri, uri=True, isolation_level=None, timeout=self._busy_timeout
                )
            else:
                if write:
                    self._path.parent.mkdir(parents=True, exist_ok=True)
                db = sqlite3.connect(
                    self._path, isolation_level=None, timeout=self._busy_timeout
                )
            try:
                db.row_factory = sqlite3.Row
                # Not possible inside a transaction. A file that is not ours is left alone.
                if write and not self._read_only and _is_ours_or_empty(db, self._schema_version):
                    db.execute("PRAGMA journal_mode = WAL")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                self._check_schema(db, create=write)
                yield db
                db.execute("COMMIT")
            finally:
                db.close()  # closing rolls back an open transaction
        except (sqlite3.Error, OSError) as error:
            action = "write" if write else "read"
            # SQLite's error name, such as SQLITE_BUSY, is a fixed word and carries no data.
            reason = getattr(error, "sqlite_errorname", None) or type(error).__name__
            raise StorageError(f"cannot {action} {self._path.name}: {reason}") from None

    def _check_schema(self, db: sqlite3.Connection, *, create: bool) -> None:
        version = _version(db)
        if version == self._schema_version:
            return
        if version == 0 and _is_empty(db) and create and not self._read_only:
            for statement in self._schema:
                db.execute(statement)
            db.execute(f"PRAGMA user_version = {self._schema_version}")
            return
        raise StorageError(f"{self._path.name}: unknown schema version {version}")


class SqliteInstrumentStore(_Database, InstrumentStore):
    """read_only is for runs; only the daily refresh writes."""

    _schema = _SCHEMA
    _schema_version = SCHEMA_VERSION

    def load(self, snapshot_id: str | None, underlyings: Collection[str]) -> InstrumentSnapshot:
        if isinstance(underlyings, str):
            raise TypeError("underlyings is a collection of names, not one name")
        with self._transaction(write=False) as db:
            if snapshot_id is None:
                found = db.execute("SELECT * FROM snapshot ORDER BY seq DESC LIMIT 1").fetchone()
            else:
                found = db.execute(
                    "SELECT * FROM snapshot WHERE snapshot_id = ?", (snapshot_id,)
                ).fetchone()
            if found is None:
                raise StorageError(f"no such snapshot in {self._path.name}")
            known = (
                "instrument.added_seq <= ? AND "
                "(instrument.replaced_seq IS NULL OR instrument.replaced_seq > ?) AND "
                f"instrument.underlying IN ({','.join('?' * len(underlyings))})"
            )
            rows = _read(db, known, (found["seq"], found["seq"], *underlyings))
        return InstrumentSnapshot(
            snapshot_id=found["snapshot_id"],
            taken_at=datetime.fromisoformat(found["taken_at"]),
            records=tuple(record for _, record in rows),
        )

    def listed_count(self) -> int | None:
        """Instruments listed in the latest snapshot, for the refresh guards; None if there is
        no snapshot. Not for read-only stores."""
        if not self._path.exists():
            return None
        with self._transaction(write=True) as db:  # an empty file left behind gets the schema
            if db.execute("SELECT 1 FROM snapshot LIMIT 1").fetchone() is None:
                return None
            found = db.execute(
                "SELECT COUNT(*) FROM instrument WHERE replaced_seq IS NULL AND valid_to IS NULL"
            ).fetchone()
        return int(found[0])

    def latest_taken_at(self) -> datetime | None:
        """When the latest snapshot was taken; None if there is no database or no snapshot.
        Creates and writes nothing."""
        if not self._path.exists():
            return None
        with self._transaction(write=False) as db:
            found = db.execute("SELECT taken_at FROM snapshot ORDER BY seq DESC LIMIT 1").fetchone()
        return None if found is None else datetime.fromisoformat(found["taken_at"])

    def snapshots(self) -> tuple[tuple[str, datetime], ...]:
        """(snapshot_id, taken_at) of every snapshot, oldest first."""
        with self._transaction(write=False) as db:
            rows = db.execute("SELECT snapshot_id, taken_at FROM snapshot ORDER BY seq").fetchall()
        return tuple((r["snapshot_id"], datetime.fromisoformat(r["taken_at"])) for r in rows)

    def underlyings(self) -> tuple[str, ...]:
        """Every underlying name any snapshot has, for `load`."""
        with self._transaction(write=False) as db:
            rows = db.execute(
                "SELECT DISTINCT underlying FROM instrument WHERE underlying IS NOT NULL"
                " ORDER BY underlying"
            ).fetchall()
        return tuple(r["underlying"] for r in rows)

    def save(self, records: Sequence[InstrumentRecord], taken_at: datetime) -> str:
        if taken_at.utcoffset() is None:
            raise StorageError("taken_at needs a timezone")
        day = taken_at.astimezone(EXCHANGE_TZ).date()
        _check(records, day)
        utc = taken_at.astimezone(UTC)
        snapshot_id = utc.strftime("%Y%m%dT%H%M%S.%fZ")
        with self._transaction(write=True) as db:
            latest = db.execute("SELECT taken_at FROM snapshot ORDER BY seq DESC LIMIT 1")
            previous = latest.fetchone()
            previous_day = None
            if previous is not None:
                previous_at = datetime.fromisoformat(previous["taken_at"])
                if utc <= previous_at:
                    raise StorageError("taken_at must be later than the latest snapshot")
                previous_day = previous_at.astimezone(EXCHANGE_TZ).date()
            seq = db.execute(
                "INSERT INTO snapshot (snapshot_id, taken_at) VALUES (?, ?)",
                (snapshot_id, utc.isoformat()),
            ).lastrowid
            assert seq is not None
            _apply(db, records, day, previous_day, seq)
        return snapshot_id


@dataclass(frozen=True, slots=True)
class Settlement:
    """A holding closed by the expiry of its contract (decision 114). Not a fill: no order was
    placed, and the price may be zero. Kept with the fills, because a restart needs both.
    """

    ts: datetime
    instrument_id: InstrumentId
    broker: BrokerName
    strategy_id: StrategyId
    price: Decimal
    fees: Decimal


@dataclass(frozen=True, slots=True)
class KillRecord:
    """The kill switch while it is on (card P5-2)."""

    ts: datetime
    reason: str
    triggered_by: str


@dataclass(frozen=True)
class KillClear:
    """One clearing of the kill switch by the operator."""

    cleared_at: datetime
    cleared_by: str
    reason: str
    record: KillRecord  # what was cleared


@dataclass(frozen=True, slots=True)
class StoredOrder:
    """An order as the order manager keeps it (card P5-3): the intent, the resolved contract and
    where it has got to. `purpose` is "entry", "exit" or "flatten".
    """

    client_tag: str
    intent_id: str
    intent_ts: datetime
    strategy_id: StrategyId
    broker: BrokerName
    instrument_id: InstrumentId
    side: Side
    order_type: OrderType
    limit_price: Decimal | None
    lots: int
    quantity: int
    lot_size: int
    purpose: str
    status: OrderStatus
    filled_qty: int
    broker_order_id: str | None
    reason: str | None
    created: datetime
    updated: datetime


_ORDER_COLUMNS = tuple(StoredOrder.__dataclass_fields__)


def _order_values(order: StoredOrder) -> tuple[object, ...]:
    def text(value: object) -> object:
        if isinstance(value, datetime):
            return value.astimezone(UTC).isoformat()
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, Side | OrderType | OrderStatus):
            return value.value
        return value

    return tuple(text(getattr(order, name)) for name in _ORDER_COLUMNS)


def _stored_order(row: sqlite3.Row) -> StoredOrder:
    def when(name: str) -> datetime:
        return datetime.fromisoformat(row[name]).astimezone(EXCHANGE_TZ)

    limit = row["limit_price"]
    return StoredOrder(
        client_tag=row["client_tag"],
        intent_id=row["intent_id"],
        intent_ts=when("intent_ts"),
        strategy_id=StrategyId(row["strategy_id"]),
        broker=BrokerName(row["broker"]),
        instrument_id=InstrumentId(row["instrument_id"]),
        side=Side(row["side"]),
        order_type=OrderType(row["order_type"]),
        limit_price=None if limit is None else Decimal(limit),
        lots=row["lots"],
        quantity=row["quantity"],
        lot_size=row["lot_size"],
        purpose=row["purpose"],
        status=OrderStatus(row["status"]),
        filled_qty=row["filled_qty"],
        broker_order_id=row["broker_order_id"],
        reason=row["reason"],
        created=when("created"),
        updated=when("updated"),
    )


class SqliteFillStore(_Database):
    """The fills, each day's first marks (card P5-5), the risk engine's state: the kill switch,
    reduce-only, the day's lockouts and the intents it has approved (card P5-2), and the order
    manager's orders (card P5-3), of one namespace.

    Bound to the mode and run that write. With `per_run`, only what was written under the same
    run_id is read back, so a new run starts empty and a restart of it finds its own. Without,
    everything of the mode is read back, whichever run wrote it, so a position survives into the
    next run (decision 114). The composition root chooses.
    """

    _schema = _FILL_SCHEMA
    _schema_version = FILLS_SCHEMA_VERSION

    def __init__(self, path: Path, mode: Mode, run_id: str, *, per_run: bool) -> None:
        super().__init__(path)
        self._mode = mode.value
        self._run_id = run_id
        self._scope = run_id if per_run else ""  # what is read back, and what is unique

    def add_fill(self, fill: FillEvent) -> None:
        """A fill already stored, by broker and fill_id, is left as it is."""
        with self._transaction(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO fill (mode, run_id, scope, broker, fill_id, ts, order_id,"
                " intent_id, strategy_id, instrument_id, side, quantity, price, fees)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self._mode,
                    self._run_id,
                    self._scope,
                    fill.broker,
                    fill.fill_id,
                    fill.ts.astimezone(UTC).isoformat(),
                    fill.order_id,
                    fill.intent_id,
                    fill.strategy_id,
                    fill.instrument_id,
                    fill.side.value,
                    fill.quantity,
                    str(fill.price),
                    str(fill.fees),
                ),
            )

    def fills(self) -> Sequence[FillEvent]:
        """In the order they were added. Empty, and nothing created, if there is no file."""
        if not self._path.exists():
            return ()
        with self._transaction(write=False) as db:
            rows = db.execute(
                "SELECT * FROM fill WHERE mode = ? AND scope = ? ORDER BY seq",
                (self._mode, self._scope),
            ).fetchall()
        return tuple(
            FillEvent(
                ts=datetime.fromisoformat(r["ts"]).astimezone(EXCHANGE_TZ),
                fill_id=r["fill_id"],
                order_id=r["order_id"],
                intent_id=r["intent_id"],
                strategy_id=StrategyId(r["strategy_id"]),
                broker=BrokerName(r["broker"]),
                instrument_id=InstrumentId(r["instrument_id"]),
                side=Side(r["side"]),
                quantity=r["quantity"],
                price=Decimal(r["price"]),
                fees=Decimal(r["fees"]),
            )
            for r in rows
        )

    def add_settlement(self, settlement: Settlement) -> None:
        """The first one of a holding is kept."""
        with self._transaction(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO settlement (mode, run_id, scope, ts, instrument_id,"
                " broker, strategy_id, price, fees) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self._mode,
                    self._run_id,
                    self._scope,
                    settlement.ts.astimezone(UTC).isoformat(),
                    settlement.instrument_id,
                    settlement.broker,
                    settlement.strategy_id,
                    str(settlement.price),
                    str(settlement.fees),
                ),
            )

    def settlements(self) -> Sequence[Settlement]:
        """In the order they were added. Empty, and nothing created, if there is no file."""
        if not self._path.exists():
            return ()
        with self._transaction(write=False) as db:
            rows = db.execute(
                "SELECT * FROM settlement WHERE mode = ? AND scope = ? ORDER BY seq",
                (self._mode, self._scope),
            ).fetchall()
        return tuple(
            Settlement(
                ts=datetime.fromisoformat(r["ts"]).astimezone(EXCHANGE_TZ),
                instrument_id=InstrumentId(r["instrument_id"]),
                broker=BrokerName(r["broker"]),
                strategy_id=StrategyId(r["strategy_id"]),
                price=Decimal(r["price"]),
                fees=Decimal(r["fees"]),
            )
            for r in rows
        )

    def kill_record(self) -> KillRecord | None:
        """None while the kill switch is off. Reading creates nothing."""
        if not self._path.exists():
            return None
        with self._transaction(write=False) as db:
            row = db.execute(
                "SELECT ts, reason, triggered_by FROM kill_switch WHERE mode = ? AND scope = ?",
                (self._mode, self._scope),
            ).fetchone()
        if row is None:
            return None
        ts = datetime.fromisoformat(row["ts"]).astimezone(EXCHANGE_TZ)
        return KillRecord(ts, row["reason"], row["triggered_by"])

    def set_kill(self, record: KillRecord) -> None:
        with self._transaction(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO kill_switch VALUES (?, ?, ?, ?, ?)",
                (
                    self._mode,
                    self._scope,
                    record.ts.astimezone(UTC).isoformat(),
                    record.reason,
                    record.triggered_by,
                ),
            )

    def clear_kill(self) -> None:
        with self._transaction(write=True) as db:
            db.execute(
                "DELETE FROM kill_switch WHERE mode = ? AND scope = ?", (self._mode, self._scope)
            )

    def clear_kill_recorded(self, cleared_by: str, reason: str, at: datetime) -> bool:
        """Clear the kill switch and a kept reduce-only, and keep who did, why and what was
        cleared, in one transaction. False, and nothing changed, if neither is on.
        """
        where = (self._mode, self._scope)
        with self._transaction(write=True) as db:
            cleared = [
                (row["ts"], row["reason"], row["triggered_by"])
                for row in db.execute(
                    "SELECT * FROM kill_switch WHERE mode = ? AND scope = ?", where
                )
            ]
            cleared += [
                (row["ts"], row["reason"], "reduce_only")
                for row in db.execute(
                    "SELECT * FROM reduce_only WHERE mode = ? AND scope = ?", where
                )
            ]
            for record in cleared:
                db.execute(
                    "INSERT INTO kill_clear (mode, scope, cleared_at, cleared_by, clear_reason,"
                    " ts, reason, triggered_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (*where, at.astimezone(UTC).isoformat(), cleared_by, reason, *record),
                )
            db.execute("DELETE FROM kill_switch WHERE mode = ? AND scope = ?", where)
            db.execute("DELETE FROM reduce_only WHERE mode = ? AND scope = ?", where)
        return bool(cleared)

    def reduce_only_reason(self) -> str | None:
        """None while not kept. Reading creates nothing."""
        if not self._path.exists():
            return None
        with self._transaction(write=False) as db:
            row = db.execute(
                "SELECT reason FROM reduce_only WHERE mode = ? AND scope = ?",
                (self._mode, self._scope),
            ).fetchone()
        return None if row is None else str(row["reason"])

    def set_reduce_only(self, reason: str, ts: datetime) -> None:
        """The first reason is kept."""
        with self._transaction(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO reduce_only VALUES (?, ?, ?, ?)",
                (self._mode, self._scope, ts.astimezone(UTC).isoformat(), reason),
            )

    def save_order(self, order: StoredOrder) -> None:
        """The order as it is now, and a line of its history if its status is new."""
        names = ", ".join(("mode", "scope", "run_id", *_ORDER_COLUMNS))
        marks = ", ".join("?" * (3 + len(_ORDER_COLUMNS)))
        changes = ", ".join(f"{name} = excluded.{name}" for name in _ORDER_COLUMNS)
        values = (self._mode, self._scope, self._run_id, *_order_values(order))
        with self._transaction(write=True) as db:
            row = db.execute(
                "SELECT status FROM orders WHERE mode = ? AND scope = ? AND client_tag = ?",
                (self._mode, self._scope, order.client_tag),
            ).fetchone()
            db.execute(
                f"INSERT INTO orders ({names}) VALUES ({marks})"
                f" ON CONFLICT (mode, scope, client_tag) DO UPDATE SET {changes}",
                values,
            )
            if row is None or row["status"] != order.status.value:
                db.execute(f"INSERT INTO order_event ({names}) VALUES ({marks})", values)

    def has_order(self, client_tag: str) -> bool:
        if not self._path.exists():
            return False
        with self._transaction(write=False) as db:
            row = db.execute(
                "SELECT 1 FROM orders WHERE mode = ? AND scope = ? AND client_tag = ?",
                (self._mode, self._scope, client_tag),
            ).fetchone()
        return row is not None

    def add_order_fill(
        self, client_tag: str, broker: BrokerName, fill_id: str, quantity: int
    ) -> bool:
        """False if this fill, by broker and fill_id, has been counted before."""
        with self._transaction(write=True) as db:
            added = db.execute(
                "INSERT OR IGNORE INTO order_fill VALUES (?, ?, ?, ?, ?, ?)",
                (self._mode, self._scope, broker, fill_id, client_tag, quantity),
            ).rowcount
        return added == 1

    def order_filled(self, client_tag: str) -> int:
        """The quantity of the fills counted for an order."""
        if not self._path.exists():
            return 0
        with self._transaction(write=False) as db:
            row = db.execute(
                "SELECT COALESCE(SUM(quantity), 0) FROM order_fill"
                " WHERE mode = ? AND scope = ? AND client_tag = ?",
                (self._mode, self._scope, client_tag),
            ).fetchone()
        return int(row[0])

    def open_orders(self) -> Sequence[StoredOrder]:
        """Orders that are not final, or whose fills are not all in, oldest first."""
        if not self._path.exists():
            return ()
        marks = ", ".join("?" * len(_FINAL))
        with self._transaction(write=False) as db:
            rows = db.execute(
                "SELECT * FROM orders WHERE mode = ? AND scope = ? AND (status NOT IN"
                f" ({marks}) OR filled_qty > (SELECT COALESCE(SUM(f.quantity), 0)"
                " FROM order_fill AS f WHERE f.mode = orders.mode AND f.scope = orders.scope"
                " AND f.client_tag = orders.client_tag)) ORDER BY rowid",
                (self._mode, self._scope, *(status.value for status in _FINAL)),
            ).fetchall()
        return tuple(_stored_order(row) for row in rows)

    def orders(self) -> Sequence[StoredOrder]:
        """Every order, oldest first. Empty, and nothing created, if there is no file."""
        if not self._path.exists():
            return ()
        with self._transaction(write=False) as db:
            rows = db.execute(
                "SELECT * FROM orders WHERE mode = ? AND scope = ? ORDER BY rowid",
                (self._mode, self._scope),
            ).fetchall()
        return tuple(_stored_order(row) for row in rows)

    def kill_clears(self) -> Sequence[KillClear]:
        """Every recorded clearing, oldest first."""
        if not self._path.exists():
            return ()
        with self._transaction(write=False) as db:
            rows = db.execute(
                "SELECT * FROM kill_clear WHERE mode = ? AND scope = ? ORDER BY seq",
                (self._mode, self._scope),
            ).fetchall()
        return tuple(
            KillClear(
                cleared_at=datetime.fromisoformat(r["cleared_at"]).astimezone(EXCHANGE_TZ),
                cleared_by=r["cleared_by"],
                reason=r["clear_reason"],
                record=KillRecord(
                    datetime.fromisoformat(r["ts"]).astimezone(EXCHANGE_TZ),
                    r["reason"],
                    r["triggered_by"],
                ),
            )
            for r in rows
        )

    def add_lockout(self, day: date, strategy_id: str, ts: datetime) -> None:
        """An empty strategy_id is the whole account."""
        with self._transaction(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO lockout VALUES (?, ?, ?, ?, ?)",
                (
                    self._mode,
                    self._scope,
                    day.isoformat(),
                    strategy_id,
                    ts.astimezone(UTC).isoformat(),
                ),
            )

    def lockouts(self, day: date) -> frozenset[str]:
        if not self._path.exists():
            return frozenset()
        with self._transaction(write=False) as db:
            rows = db.execute(
                "SELECT strategy_id FROM lockout WHERE mode = ? AND scope = ? AND day = ?",
                (self._mode, self._scope, day.isoformat()),
            ).fetchall()
        return frozenset(r["strategy_id"] for r in rows)

    def add_intent(self, intent_id: str, ts: datetime) -> bool:
        """False, and nothing changed, if it is already there."""
        with self._transaction(write=True) as db:
            added = db.execute(
                "INSERT OR IGNORE INTO intent VALUES (?, ?, ?, ?)",
                (self._mode, self._scope, intent_id, ts.astimezone(UTC).isoformat()),
            ).rowcount
        return added == 1

    def has_intent(self, intent_id: str) -> bool:
        if not self._path.exists():
            return False
        with self._transaction(write=False) as db:
            row = db.execute(
                "SELECT 1 FROM intent WHERE mode = ? AND scope = ? AND intent_id = ?",
                (self._mode, self._scope, intent_id),
            ).fetchone()
        return row is not None

    def add_mark(self, day: date, instrument_id: InstrumentId, price: Decimal) -> None:
        with self._transaction(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO mark VALUES (?, ?, ?, ?, ?)",
                (self._mode, self._scope, day.isoformat(), instrument_id, str(price)),
            )

    def marks(self, day: date) -> Mapping[InstrumentId, Decimal]:
        if not self._path.exists():
            return {}
        with self._transaction(write=False) as db:
            rows = db.execute(
                "SELECT instrument_id, price FROM mark WHERE mode = ? AND scope = ? AND day = ?",
                (self._mode, self._scope, day.isoformat()),
            ).fetchall()
        return {InstrumentId(r["instrument_id"]): Decimal(r["price"]) for r in rows}


def _version(db: sqlite3.Connection) -> int:
    return int(db.execute("PRAGMA user_version").fetchone()[0])


def _is_empty(db: sqlite3.Connection) -> bool:
    return bool(db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0)


def _is_ours_or_empty(db: sqlite3.Connection, ours: int) -> bool:
    version = _version(db)
    return version == ours or (version == 0 and _is_empty(db))


def _check(records: Sequence[InstrumentRecord], day: date) -> None:
    """save takes what the dump lists on one day; the store works out validity itself."""
    if not records:
        raise StorageError("the list of records is empty")
    seen: set[InstrumentId] = set()
    for record in records:
        if record.instrument_id in seen:
            raise StorageError("an instrument_id appears twice")
        seen.add(record.instrument_id)
        if record.valid_from != day:
            raise StorageError("valid_from must be the date of taken_at in India")
        if record.valid_to is not None:
            raise StorageError("valid_to must be None")
        if record.synthesised:
            raise StorageError("a synthesised record is not stored")
        if any(b.instrument_id != record.instrument_id for b in record.brokers):
            raise StorageError("a broker row names another instrument_id")


def _apply(
    db: sqlite3.Connection,
    records: Sequence[InstrumentRecord],
    day: date,
    previous_day: date | None,
    seq: int,
) -> None:
    # Periods that ended before today cannot change, so they are not read.
    current = {
        record.instrument_id: (row_id, record)
        for row_id, record in _read(
            db,
            "instrument.replaced_seq IS NULL AND "
            "(instrument.valid_to IS NULL OR instrument.valid_to >= ?)",
            (day.isoformat(),),
        )
    }
    for record in records:
        found = current.pop(record.instrument_id, None)
        if found is None:
            _insert(db, record, seq)  # new, or back after an earlier period
            continue
        row_id, old = found
        if _values(old) == _values(record):
            if old.valid_to is None:
                continue
            # Dropped by an earlier save today and listed again: the period goes on.
            _replace(db, row_id, seq)
            _insert(db, replace(old, valid_to=None), seq)
            continue
        _replace(db, row_id, seq)
        if old.valid_from < day:  # otherwise a second save today replaces today's version
            _insert(db, replace(old, valid_to=day - timedelta(days=1)), seq)
        _insert(db, record, seq)

    # What is left is not in the dump any more.
    for row_id, old in current.values():
        if old.valid_to is not None:
            continue
        assert previous_day is not None  # an open version came from an earlier save
        expired = old.expiry is not None and old.valid_from <= old.expiry < day
        _replace(db, row_id, seq)
        _insert(db, replace(old, valid_to=old.expiry if expired else previous_day), seq)


def _values(record: InstrumentRecord) -> InstrumentRecord:
    """Everything that makes two versions different: not the validity, not the broker order."""
    brokers = tuple(sorted(record.brokers, key=lambda b: b.broker))
    return replace(record, valid_from=date.min, valid_to=None, brokers=brokers)


def _replace(db: sqlite3.Connection, row_id: int, seq: int) -> None:
    db.execute("UPDATE instrument SET replaced_seq = ? WHERE row_id = ?", (seq, row_id))


def _insert(db: sqlite3.Connection, record: InstrumentRecord, seq: int) -> None:
    row_id = db.execute(
        "INSERT INTO instrument (instrument_id, kind, exchange, underlying, expiry, strike,"
        " opt_type, isin, lot_size, tick_size, valid_from, valid_to, added_seq)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            record.instrument_id,
            record.kind.value,
            record.exchange,
            record.underlying,
            None if record.expiry is None else record.expiry.isoformat(),
            None if record.strike is None else str(record.strike),
            None if record.opt_type is None else record.opt_type.value,
            record.isin,
            record.lot_size,
            str(record.tick_size),
            record.valid_from.isoformat(),
            None if record.valid_to is None else record.valid_to.isoformat(),
            seq,
        ),
    ).lastrowid
    db.executemany(
        "INSERT INTO broker_instrument VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                row_id,
                b.broker,
                b.exchange,
                b.broker_symbol,
                b.broker_token,
                b.lot_size,
                str(b.tick_size),
            )
            for b in record.brokers
        ],
    )


def _read(
    db: sqlite3.Connection, where: str, parameters: Iterable[object]
) -> list[tuple[int, InstrumentRecord]]:
    """(row_id, record) for the matching rows, ordered by instrument_id and valid_from."""
    values = tuple(parameters)
    brokers: dict[int, list[sqlite3.Row]] = {}
    for row in db.execute(
        "SELECT broker_instrument.* FROM broker_instrument"
        f" JOIN instrument USING (row_id) WHERE {where} ORDER BY broker",
        values,
    ):
        brokers.setdefault(row["row_id"], []).append(row)
    rows = db.execute(
        f"SELECT * FROM instrument WHERE {where} ORDER BY instrument_id, valid_from", values
    )
    return [(row["row_id"], _record(row, brokers.get(row["row_id"], []))) for row in rows]


def _record(row: sqlite3.Row, brokers: Sequence[sqlite3.Row]) -> InstrumentRecord:
    instrument_id = InstrumentId(row["instrument_id"])
    return InstrumentRecord(
        instrument_id=instrument_id,
        kind=InstrumentKind(row["kind"]),
        exchange=row["exchange"],
        underlying=row["underlying"],
        expiry=None if row["expiry"] is None else date.fromisoformat(row["expiry"]),
        strike=None if row["strike"] is None else Decimal(row["strike"]),
        opt_type=None if row["opt_type"] is None else OptionType(row["opt_type"]),
        isin=row["isin"],
        lot_size=row["lot_size"],
        tick_size=Decimal(row["tick_size"]),
        valid_from=date.fromisoformat(row["valid_from"]),
        valid_to=None if row["valid_to"] is None else date.fromisoformat(row["valid_to"]),
        brokers=tuple(
            BrokerInstrument(
                broker=BrokerName(b["broker"]),
                instrument_id=instrument_id,
                exchange=b["exchange"],
                broker_symbol=b["broker_symbol"],
                broker_token=b["broker_token"],
                lot_size=b["lot_size"],
                tick_size=Decimal(b["tick_size"]),
            )
            for b in brokers
        ),
    )
