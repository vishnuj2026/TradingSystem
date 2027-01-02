"""The shared reference database: instruments, validity and snapshots (task P1-1).

All instruments, lot sizes, ticks and dates here are made up.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Collection
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from trading.core.clock import EXCHANGE_TZ
from trading.core.errors import SafeMessageError
from trading.core.events import FillEvent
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
    cash_id,
    option_id,
)
from trading.storage import sqlite as storage_module
from trading.storage.sqlite import SqliteInstrumentStore, StorageError

D1 = date(2026, 3, 2)
D2 = date(2026, 3, 3)
D3 = date(2026, 3, 4)
D5 = date(2026, 3, 6)
EXPIRY = date(2026, 3, 3)
FAR_EXPIRY = date(2026, 3, 31)
ALL = ("NIFTY", "SENSEX", "INDIAVIX")


def morning(day: date, hour: int = 8) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=EXCHANGE_TZ)


def broker_row(
    instrument_id: InstrumentId,
    broker: str = "zerodha",
    token: str = "1001",
    lot_size: int = 75,
    tick_size: str = "0.05",
) -> BrokerInstrument:
    return BrokerInstrument(
        broker=BrokerName(broker),
        instrument_id=instrument_id,
        exchange="NFO",
        broker_symbol=f"SYM{token}",
        broker_token=token,
        lot_size=lot_size,
        tick_size=Decimal(tick_size),
    )


def option(
    day: date,
    *,
    expiry: date = FAR_EXPIRY,
    strike: str = "26000",
    lot_size: int = 75,
    tick_size: str = "0.05",
    underlying: str = "NIFTY",
) -> InstrumentRecord:
    instrument_id = option_id("NFO", underlying, expiry, Decimal(strike), OptionType.CE)
    return InstrumentRecord(
        instrument_id=instrument_id,
        kind=InstrumentKind.OPT,
        exchange="NFO",
        underlying=underlying,
        expiry=expiry,
        strike=Decimal(strike),
        opt_type=OptionType.CE,
        isin=None,
        lot_size=lot_size,
        tick_size=Decimal(tick_size),
        valid_from=day,
        valid_to=None,
        brokers=(broker_row(instrument_id, lot_size=lot_size, tick_size=tick_size),),
    )


def index(day: date, symbol: str = "NIFTY50", underlying: str = "NIFTY") -> InstrumentRecord:
    instrument_id = cash_id("NSE", symbol)
    return InstrumentRecord(
        instrument_id=instrument_id,
        kind=InstrumentKind.IDX,
        exchange="NSE",
        underlying=underlying,
        expiry=None,
        strike=None,
        opt_type=None,
        isin=None,
        lot_size=1,
        tick_size=Decimal("0.05"),
        valid_from=day,
        valid_to=None,
        brokers=(broker_row(instrument_id, token="2"),),
    )


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "reference" / "instruments.sqlite"


@pytest.fixture
def store(path: Path) -> SqliteInstrumentStore:
    return SqliteInstrumentStore(path)


def periods(
    snapshot: InstrumentSnapshot, instrument_id: InstrumentId
) -> list[tuple[date, date | None, int]]:
    return [
        (r.valid_from, r.valid_to, r.lot_size)
        for r in snapshot.records
        if r.instrument_id == instrument_id
    ]


def lot_size_on(snapshot: InstrumentSnapshot, instrument_id: InstrumentId, on: date) -> int:
    [found] = [
        size
        for start, end, size in periods(snapshot, instrument_id)
        if start <= on and (end is None or on <= end)
    ]
    return found


# --- Round trip -------------------------------------------------------------------------


def test_a_saved_record_is_read_back_equal_with_exact_decimals(
    store: SqliteInstrumentStore,
) -> None:
    record = option(D1, strike="102.5", tick_size="0.0025")
    second = broker_row(record.instrument_id, broker="upstox", token="NSE_FO|9", lot_size=80)
    record = replace(record, brokers=(second, *record.brokers))
    equity = replace(index(D1, "RELIANCE"), kind=InstrumentKind.EQ, isin="FAKE00000001")

    snapshot_id = store.save([record, equity], morning(D1))
    loaded = store.load(snapshot_id, ALL)

    assert loaded.snapshot_id == snapshot_id
    assert loaded.taken_at == morning(D1)
    assert loaded.taken_at.utcoffset() == timedelta(0)
    assert loaded.records == (record, equity)  # NFO sorts before NSE
    [got, _] = loaded.records
    assert str(got.strike) == "102.5"
    assert str(got.tick_size) == "0.0025"
    assert [b.broker for b in got.brokers] == ["upstox", "zerodha"]  # ordered by broker


def test_the_latest_snapshot_is_loaded_when_no_id_is_given(store: SqliteInstrumentStore) -> None:
    store.save([option(D1)], morning(D1))
    latest = store.save([option(D2)], morning(D2))
    assert store.load(None, ALL).snapshot_id == latest


def test_the_data_survives_a_new_store_on_the_same_file(path: Path) -> None:
    snapshot_id = SqliteInstrumentStore(path).save([option(D1)], morning(D1))
    loaded = SqliteInstrumentStore(path, read_only=True).load(snapshot_id, ALL)
    assert loaded.records == (option(D1),)


def test_times_are_stored_in_utc(store: SqliteInstrumentStore, path: Path) -> None:
    store.save([option(D1)], morning(D1))
    connection = sqlite3.connect(path)
    try:
        [(text,)] = connection.execute("SELECT taken_at FROM snapshot").fetchall()
    finally:
        connection.close()
    assert datetime.fromisoformat(text) == morning(D1)
    assert text.endswith("+00:00")


# --- Validity ---------------------------------------------------------------------------


def test_two_lot_sizes_are_returned_on_each_side_of_the_change(
    store: SqliteInstrumentStore,
) -> None:
    store.save([option(D1, lot_size=75)], morning(D1))
    store.save([option(D2, lot_size=75)], morning(D2))
    store.save([option(D3, lot_size=65)], morning(D3))

    snapshot = store.load(None, ALL)
    instrument_id = option(D1).instrument_id
    assert periods(snapshot, instrument_id) == [(D1, D2, 75), (D3, None, 65)]
    assert lot_size_on(snapshot, instrument_id, D2) == 75
    assert lot_size_on(snapshot, instrument_id, D3) == 65


def test_an_unchanged_instrument_keeps_one_version(
    store: SqliteInstrumentStore, path: Path
) -> None:
    store.save([option(D1)], morning(D1))
    # The same value written differently is not a change.
    store.save([option(D2, tick_size="0.050")], morning(D2))
    connection = sqlite3.connect(path)
    try:
        [(rows,)] = connection.execute("SELECT COUNT(*) FROM instrument").fetchall()
    finally:
        connection.close()
    assert rows == 1
    assert periods(store.load(None, ALL), option(D1).instrument_id) == [(D1, None, 75)]


def test_a_changed_broker_token_is_a_new_version(store: SqliteInstrumentStore) -> None:
    store.save([option(D1)], morning(D1))
    changed = option(D2)
    changed = replace(changed, brokers=(broker_row(changed.instrument_id, token="7777"),))
    store.save([changed], morning(D2))
    records = store.load(None, ALL).records
    assert [r.brokers[0].broker_token for r in records] == ["1001", "7777"]


def test_a_second_save_on_the_same_day_replaces_that_days_version(
    store: SqliteInstrumentStore,
) -> None:
    store.save([option(D1, lot_size=75)], morning(D1))
    store.save([option(D2, lot_size=70)], morning(D2, 7))
    store.save([option(D2, lot_size=65)], morning(D2, 8))
    assert periods(store.load(None, ALL), option(D1).instrument_id) == [
        (D1, D1, 75),
        (D2, None, 65),
    ]


def test_valid_to_of_an_expired_option_is_its_expiry_date(store: SqliteInstrumentStore) -> None:
    expiring = option(D1, expiry=EXPIRY)
    store.save([expiring, index(D1)], morning(D1))
    # No refresh on the expiry date itself: valid_to is still the expiry, not D1.
    store.save([index(D3)], morning(D3))

    snapshot = store.load(None, ALL)
    assert periods(snapshot, expiring.instrument_id) == [(D1, EXPIRY, 75)]


def test_valid_to_of_a_contract_that_disappears_early_is_the_last_listed_date(
    store: SqliteInstrumentStore,
) -> None:
    store.save([option(D1), index(D1)], morning(D1))
    store.save([option(D2), index(D2)], morning(D2))
    store.save([index(D5)], morning(D5))
    assert periods(store.load(None, ALL), option(D1).instrument_id) == [(D1, D2, 75)]


def test_a_cash_instrument_that_disappears_ends_on_the_last_listed_date(
    store: SqliteInstrumentStore,
) -> None:
    store.save([option(D1), index(D1)], morning(D1))
    store.save([option(D5)], morning(D5))
    assert periods(store.load(None, ALL), index(D1).instrument_id) == [(D1, D1, 1)]


def test_an_instrument_missing_on_its_expiry_date_ends_on_the_last_listed_date(
    store: SqliteInstrumentStore,
) -> None:
    expiring = option(D1, expiry=EXPIRY)
    store.save([expiring, index(D1)], morning(D1))
    store.save([index(EXPIRY)], morning(EXPIRY))
    assert periods(store.load(None, ALL), expiring.instrument_id) == [(D1, D1, 75)]


def test_an_expired_contract_is_still_found_after_later_refreshes(
    store: SqliteInstrumentStore,
) -> None:
    expiring = option(D1, expiry=EXPIRY)
    store.save([expiring, index(D1)], morning(D1))
    for day in (D3, D5):
        store.save([index(day)], morning(day))
    records = store.load(None, ALL).records
    assert replace(expiring, valid_to=EXPIRY) in records


def test_an_instrument_that_comes_back_starts_a_new_period(store: SqliteInstrumentStore) -> None:
    store.save([option(D1), index(D1)], morning(D1))
    store.save([index(D2)], morning(D2))
    store.save([option(D3), index(D3)], morning(D3))
    assert periods(store.load(None, ALL), option(D1).instrument_id) == [
        (D1, D1, 75),
        (D3, None, 75),
    ]


@pytest.mark.parametrize("lot_size", [75, 65])
def test_no_date_has_two_versions_after_a_same_day_drop_and_return(
    store: SqliteInstrumentStore, lot_size: int
) -> None:
    store.save([option(D1), index(D1)], morning(D1))
    store.save([index(D2)], morning(D2, 6))
    store.save([option(D2), index(D2)], morning(D2, 7))  # first seen again on D2
    store.save([index(D2)], morning(D2, 8))
    store.save([option(D2, lot_size=lot_size), index(D2)], morning(D2, 9))

    snapshot = store.load(None, ALL)
    instrument_id = option(D1).instrument_id
    assert lot_size_on(snapshot, instrument_id, D1) == 75
    assert lot_size_on(snapshot, instrument_id, D2) == lot_size  # exactly one, or it raises


def test_the_day_of_a_save_is_the_date_in_india(store: SqliteInstrumentStore) -> None:
    late_utc = datetime(2026, 3, 2, 20, 0, tzinfo=UTC)  # already 3 March in India
    with pytest.raises(StorageError, match="valid_from"):
        store.save([option(D1)], late_utc)
    store.save([option(D2)], late_utc)


# --- Snapshots --------------------------------------------------------------------------


def test_an_earlier_snapshot_gives_the_same_records_after_later_saves(
    store: SqliteInstrumentStore,
) -> None:
    expiring = option(D1, expiry=EXPIRY, strike="25900")
    dropped = option(D1, strike="26100")
    first_id = store.save([option(D1), expiring, dropped], morning(D1))
    first = store.load(first_id, ALL)

    store.save([option(D3, lot_size=65)], morning(D3))  # changes, expires and drops
    store.save([option(D5, lot_size=65), dropped_again(D5)], morning(D5))

    assert store.load(first_id, ALL) == first
    assert all(r.valid_to is None for r in first.records)
    latest = store.load(None, ALL)
    assert periods(latest, expiring.instrument_id) == [(D1, EXPIRY, 75)]
    assert periods(latest, dropped.instrument_id) == [(D1, D1, 75), (D5, None, 75)]


def dropped_again(day: date) -> InstrumentRecord:
    return option(day, strike="26100")


def test_an_unknown_snapshot_id_is_refused(store: SqliteInstrumentStore) -> None:
    store.save([option(D1)], morning(D1))
    with pytest.raises(StorageError, match="snapshot"):
        store.load("20000101T000000.000000Z", ALL)


def test_an_empty_database_has_no_latest_snapshot(store: SqliteInstrumentStore) -> None:
    with pytest.raises(StorageError):
        store.load(None, ALL)


@pytest.mark.parametrize(
    ("underlyings", "expected"),
    [
        (("NIFTY",), {"NFO:NIFTY:OPT:2026-03-31:26000:CE", "NSE:NIFTY50"}),
        (("SENSEX",), {"NFO:SENSEX:OPT:2026-03-31:26000:CE"}),
        (("INDIAVIX",), {"NSE:INDIAVIX"}),
        ((), set()),
    ],
)
def test_a_load_returns_only_the_listed_underlyings_and_indices(
    store: SqliteInstrumentStore, underlyings: Collection[str], expected: set[str]
) -> None:
    store.save(
        [
            option(D1),
            option(D1, underlying="SENSEX"),
            option(D1, underlying="BANKFAKE"),
            index(D1),
            index(D1, "INDIAVIX", "INDIAVIX"),
        ],
        morning(D1),
    )
    assert {r.instrument_id for r in store.load(None, underlyings).records} == expected


def test_a_single_string_is_not_a_list_of_underlyings(store: SqliteInstrumentStore) -> None:
    store.save([option(D1)], morning(D1))
    with pytest.raises(TypeError):
        store.load(None, "NIFTY")


# --- What save refuses ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("records", "match"),
    [
        ([], "empty"),
        ([option(D2), option(D2)], "twice"),
        ([option(D1)], "valid_from"),
        ([replace(option(D2), valid_to=D5)], "valid_to"),
        ([replace(option(D2), synthesised=True)], "synthesised"),
        ([replace(option(D2), brokers=(broker_row(cash_id("NSE", "OTHER")),))], "broker"),
    ],
)
def test_bad_records_are_refused_and_nothing_changes(
    store: SqliteInstrumentStore, records: list[InstrumentRecord], match: str
) -> None:
    first_id = store.save([option(D1)], morning(D1))
    with pytest.raises(StorageError, match=match):
        store.save(records, morning(D2))
    assert store.load(None, ALL).snapshot_id == first_id


@pytest.mark.parametrize("taken_at", [morning(D2), morning(D2, 7)])
def test_a_save_must_be_later_than_the_latest_snapshot(
    store: SqliteInstrumentStore, taken_at: datetime
) -> None:
    store.save([option(D2)], morning(D2))
    with pytest.raises(StorageError, match="later"):
        store.save([option(D2, lot_size=65)], taken_at)


def test_a_time_without_a_zone_is_refused(store: SqliteInstrumentStore) -> None:
    with pytest.raises(StorageError, match="timezone"):
        store.save([option(D1)], datetime(2026, 3, 2, 8))


def test_refusals_are_safe_to_log_and_carry_no_data(store: SqliteInstrumentStore) -> None:
    with pytest.raises(StorageError) as caught:
        store.save([option(D2), option(D2)], morning(D2))
    assert isinstance(caught.value, SafeMessageError)
    assert "NIFTY" not in str(caught.value)


# --- Failure, read-only and schema version ----------------------------------------------


def _twice_the_same_broker(day: date) -> InstrumentRecord:
    """Passes the checks, then breaks the primary key while rows are being written."""
    record = option(day, strike="26500")
    return replace(record, brokers=record.brokers * 2)


def test_a_write_that_fails_half_way_changes_nothing(store: SqliteInstrumentStore) -> None:
    first_id = store.save([option(D1), index(D1)], morning(D1))
    before = store.load(first_id, ALL)

    with pytest.raises(StorageError):
        store.save([option(D2, lot_size=65), _twice_the_same_broker(D2)], morning(D2))

    assert store.load(None, ALL) == before
    store.save([option(D2, lot_size=65), index(D2)], morning(D2))  # still usable


def test_a_failed_first_write_leaves_a_usable_file(store: SqliteInstrumentStore) -> None:
    with pytest.raises(StorageError):
        store.save([_twice_the_same_broker(D1)], morning(D1))
    store.save([option(D1)], morning(D1))
    assert store.load(None, ALL).records == (option(D1),)


def test_a_read_only_connection_cannot_write(path: Path) -> None:
    first_id = SqliteInstrumentStore(path).save([option(D1)], morning(D1))
    reader = SqliteInstrumentStore(path, read_only=True)
    content = path.read_bytes()

    with pytest.raises(StorageError) as caught:
        reader.save([option(D2, lot_size=65)], morning(D2))

    assert isinstance(caught.value.__context__, sqlite3.OperationalError)  # SQLite refused
    assert path.read_bytes() == content
    assert reader.load(None, ALL).snapshot_id == first_id


def test_a_read_only_store_does_not_create_a_missing_file(path: Path) -> None:
    with pytest.raises(StorageError):
        SqliteInstrumentStore(path, read_only=True).load(None, ALL)
    assert not path.exists()


@pytest.mark.parametrize(
    "statement",
    ["PRAGMA user_version = 99", "PRAGMA user_version = 0"],
    ids=["newer-version", "tables-without-a-version"],
)
def test_an_unknown_schema_version_is_refused(path: Path, statement: str) -> None:
    store = SqliteInstrumentStore(path)
    store.save([option(D1)], morning(D1))
    connection = sqlite3.connect(path)
    connection.execute(statement)
    connection.commit()
    connection.close()

    with pytest.raises(StorageError, match="schema version"):
        store.load(None, ALL)
    with pytest.raises(StorageError, match="schema version"):
        store.save([option(D2)], morning(D2))


def test_a_file_that_is_not_a_database_is_refused(path: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_text("not a database, only text " * 100)
    with pytest.raises(StorageError):
        SqliteInstrumentStore(path).load(None, ALL)


# --- Readers, writers and locks ---------------------------------------------------------


def journal_mode(path: Path) -> str:
    connection = sqlite3.connect(path)
    try:
        return str(connection.execute("PRAGMA journal_mode").fetchone()[0])
    finally:
        connection.close()


def test_the_writer_uses_write_ahead_logging(store: SqliteInstrumentStore, path: Path) -> None:
    store.save([option(D1)], morning(D1))
    assert journal_mode(path) == "wal"


def test_a_file_with_an_unknown_schema_is_not_converted(path: Path) -> None:
    path.parent.mkdir(parents=True)
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE other (x)")
    connection.commit()
    connection.close()
    content = path.read_bytes()

    with pytest.raises(StorageError, match="schema version"):
        SqliteInstrumentStore(path).save([option(D1)], morning(D1))

    assert path.read_bytes() == content


def test_a_reader_during_a_write_sees_the_earlier_snapshot(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = SqliteInstrumentStore(path)
    reader = SqliteInstrumentStore(path, read_only=True, busy_timeout=0.1)
    writer.save([option(D1), index(D1)], morning(D1))
    before = reader.load(None, ALL)
    during: list[InstrumentSnapshot] = []
    apply = storage_module._apply

    def apply_then_read(*args: Any) -> None:
        apply(*args)  # every row is written, nothing is committed
        during.append(reader.load(None, ALL))

    monkeypatch.setattr(storage_module, "_apply", apply_then_read)
    writer.save([option(D2, lot_size=65)], morning(D2))

    assert during == [before]
    assert reader.load(None, ALL) != before


def locked_by_another(path: Path, *statements: str) -> sqlite3.Connection:
    connection = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    for statement in statements:
        connection.execute(statement)
    return connection


def test_a_reader_that_is_locked_out_gets_a_clear_error(path: Path) -> None:
    SqliteInstrumentStore(path).save([option(D1)], morning(D1))
    other = locked_by_another(
        path,
        "PRAGMA locking_mode = EXCLUSIVE",
        "BEGIN EXCLUSIVE",
        "UPDATE snapshot SET taken_at = taken_at",
    )
    try:
        with pytest.raises(StorageError, match="cannot read .*SQLITE_BUSY"):
            SqliteInstrumentStore(path, read_only=True, busy_timeout=0.1).load(None, ALL)
    finally:
        other.close()


def test_a_second_writer_gives_up_after_the_busy_timeout(path: Path) -> None:
    store = SqliteInstrumentStore(path, busy_timeout=0.1)
    first_id = store.save([option(D1)], morning(D1))
    other = locked_by_another(path, "BEGIN IMMEDIATE")
    try:
        with pytest.raises(StorageError, match="cannot write .*SQLITE_BUSY"):
            store.save([option(D2, lot_size=65)], morning(D2))
    finally:
        other.close()
    assert store.load(None, ALL).snapshot_id == first_id


def test_a_writer_waits_for_a_lock_that_is_released_in_time(path: Path) -> None:
    store = SqliteInstrumentStore(path, busy_timeout=10)
    store.save([option(D1)], morning(D1))
    other = locked_by_another(path, "BEGIN IMMEDIATE")
    release = threading.Timer(0.2, lambda: other.execute("ROLLBACK"))
    release.start()
    try:
        store.save([option(D2)], morning(D2))
    finally:
        release.join()
        other.close()


def test_an_instrument_cannot_have_two_open_versions(
    store: SqliteInstrumentStore, path: Path
) -> None:
    store.save([option(D1)], morning(D1))
    connection = sqlite3.connect(path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO instrument SELECT NULL, instrument_id, kind, exchange, underlying,"
                " expiry, strike, opt_type, isin, lot_size, tick_size, valid_from, valid_to,"
                " added_seq, replaced_seq FROM instrument"
            )
    finally:
        connection.close()


# --- The listed count, for the refresh guards -------------------------------------------


def test_no_database_has_no_listed_count_and_none_is_made(path: Path) -> None:
    assert SqliteInstrumentStore(path).listed_count() is None
    assert not path.exists()


def test_a_database_without_a_snapshot_has_no_listed_count(path: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    assert SqliteInstrumentStore(path).listed_count() is None


def test_the_listed_count_leaves_out_what_is_gone(store: SqliteInstrumentStore) -> None:
    store.save([option(D1), index(D1)], morning(D1))
    assert store.listed_count() == 2
    store.save([index(D2)], morning(D2))
    assert store.listed_count() == 1


def test_the_latest_taken_at_is_the_last_saves(tmp_path: Path) -> None:
    path = tmp_path / "reference.sqlite"
    writer = SqliteInstrumentStore(path)
    writer.save([option(D1)], morning(D1))
    writer.save([option(D2)], morning(D2, 9))
    for store in (writer, SqliteInstrumentStore(path, read_only=True)):
        found = store.latest_taken_at()
        assert found == morning(D2, 9)
        assert found is not None and found.utcoffset() is not None


@pytest.mark.parametrize("read_only", [False, True])
def test_with_no_database_there_is_no_latest_and_none_is_created(
    tmp_path: Path, read_only: bool
) -> None:
    path = tmp_path / "reference.sqlite"
    assert SqliteInstrumentStore(path, read_only=read_only).latest_taken_at() is None
    assert not path.exists()


def test_the_latest_of_a_file_that_is_not_a_database_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "reference.sqlite"
    path.write_bytes(b"not a database " * 100)
    with pytest.raises(StorageError):
        SqliteInstrumentStore(path, read_only=True).latest_taken_at()


# --- Fills (card P5-5) ------------------------------------------------------------------


def made_up_fill(fill_id: str, broker: str = "simulated") -> FillEvent:
    return FillEvent(
        ts=datetime(2026, 1, 5, 10, 0, tzinfo=EXCHANGE_TZ), fill_id=fill_id, order_id="o",
        intent_id="i", strategy_id=StrategyId("st"), broker=BrokerName(broker),
        instrument_id=InstrumentId("NFO:MADEUP:CE"), side=Side.SELL, quantity=65,
        price=Decimal("101.05"), fees=Decimal("0.10"),
    )


def test_fills_are_read_back_as_stored_and_in_order(tmp_path: Path) -> None:
    path = tmp_path / "new" / "fills.sqlite"
    store = storage_module.SqliteFillStore(path, Mode.PAPER, "run-1", per_run=False)
    assert store.fills() == ()
    fills = [made_up_fill("2"), made_up_fill("1"), made_up_fill("1", "other")]
    for fill in fills:
        store.add_fill(fill)
    store.add_fill(fills[0])  # the same one again
    again = storage_module.SqliteFillStore(path, Mode.PAPER, "run-2", per_run=False).fills()
    assert list(again) == fills
    assert str(again[0].fees) == "0.10" and again[0].ts.utcoffset() == timedelta(hours=5.5)
    db = sqlite3.connect(path)
    assert {tuple(r) for r in db.execute("SELECT mode, run_id FROM fill")} == {("paper", "run-1")}
    db.close()


def test_the_fills_of_one_mode_are_not_those_of_another(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    storage_module.SqliteFillStore(path, Mode.PAPER, "p", per_run=False).add_fill(made_up_fill("1"))
    assert storage_module.SqliteFillStore(path, Mode.LIVE, "l", per_run=False).fills() == ()


def backtest_store(path: Path, run_id: str) -> storage_module.SqliteFillStore:
    return storage_module.SqliteFillStore(path, Mode.BACKTEST, run_id, per_run=True)


def test_two_runs_scoped_by_run_id_share_no_fills_and_no_marks(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    held, day = InstrumentId("NFO:MADEUP:CE"), date(2026, 1, 6)
    first = backtest_store(path, "run-1")
    first.add_fill(made_up_fill("1"))
    first.add_mark(day, held, Decimal("110"))
    second = backtest_store(path, "run-2")
    assert second.fills() == () and second.marks(day) == {}
    # A replay gives the same fill ids again: they are the second run's own.
    second.add_fill(made_up_fill("1"))
    second.add_mark(day, held, Decimal("99"))
    assert list(second.fills()) == [made_up_fill("1")]
    assert second.marks(day) == {held: Decimal("99")}
    again = backtest_store(path, "run-1")
    assert list(again.fills()) == [made_up_fill("1")]
    assert again.marks(day) == {held: Decimal("110")}


def test_the_first_mark_of_a_day_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    store = storage_module.SqliteFillStore(path, Mode.PAPER, "r", per_run=False)
    held, day = InstrumentId("NFO:MADEUP:CE"), date(2026, 1, 6)
    store.add_mark(day, held, Decimal("110.50"))
    store.add_mark(day, held, Decimal("99"))
    assert store.marks(day) == {held: Decimal("110.50")}
    assert store.marks(date(2026, 1, 7)) == {}


def test_a_database_of_something_else_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "reference.sqlite"
    SqliteInstrumentStore(path).save([option(D1)], morning(D1))
    with pytest.raises(StorageError, match="schema version"):
        store = storage_module.SqliteFillStore(path, Mode.PAPER, "r", per_run=False)
        store.add_fill(made_up_fill("1"))


def made_up_settlement(price: str = "12.50") -> storage_module.Settlement:
    return storage_module.Settlement(
        ts=datetime(2026, 1, 6, 15, 30, tzinfo=EXCHANGE_TZ),
        instrument_id=InstrumentId("NFO:MADEUP:CE"), broker=BrokerName("simulated"),
        strategy_id=StrategyId("st"), price=Decimal(price), fees=Decimal("23.60"),
    )


def test_a_settlement_is_read_back_and_the_first_one_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    store = storage_module.SqliteFillStore(path, Mode.PAPER, "r", per_run=False)
    assert store.settlements() == ()

    store.add_settlement(made_up_settlement())
    store.add_settlement(made_up_settlement("99"))

    assert list(store.settlements()) == [made_up_settlement()]


def test_settlements_have_the_scope_of_the_fills(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    backtest_store(path, "run-1").add_settlement(made_up_settlement())

    assert backtest_store(path, "run-2").settlements() == ()
    assert len(backtest_store(path, "run-1").settlements()) == 1
    assert storage_module.SqliteFillStore(path, Mode.PAPER, "p", per_run=False).settlements() == ()


# --- the risk engine's state (card P5-2) ----------------------------------------------------


def test_the_kill_switch_is_read_back_until_it_is_cleared(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    store = storage_module.SqliteFillStore(path, Mode.PAPER, "r", per_run=False)
    assert store.kill_record() is None
    assert not path.exists()  # reading creates nothing
    record = storage_module.KillRecord(datetime(2026, 1, 6, 4, 30, tzinfo=UTC), "made up", "x")
    store.set_kill(record)
    assert storage_module.SqliteFillStore(path, Mode.PAPER, "s", per_run=False).kill_record() == (
        record
    )
    assert storage_module.SqliteFillStore(path, Mode.LIVE, "r", per_run=False).kill_record() is None
    store.clear_kill()
    assert store.kill_record() is None


def test_an_intent_is_added_once(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    ts = datetime(2026, 1, 6, 4, 30, tzinfo=UTC)
    store = storage_module.SqliteFillStore(path, Mode.BACKTEST, "one", per_run=True)
    assert not store.has_intent("i")
    assert store.add_intent("i", ts)
    assert not store.add_intent("i", ts)
    assert store.has_intent("i")
    other = storage_module.SqliteFillStore(path, Mode.BACKTEST, "two", per_run=True)
    assert not other.has_intent("i")
    assert other.add_intent("i", ts)


def test_a_lockout_is_read_back_for_its_day_only(tmp_path: Path) -> None:
    path, day = tmp_path / "fills.sqlite", date(2026, 1, 6)
    ts = datetime(2026, 1, 6, 10, tzinfo=EXCHANGE_TZ)
    store = storage_module.SqliteFillStore(path, Mode.PAPER, "r", per_run=False)
    assert store.lockouts(day) == frozenset()
    assert not path.exists()
    store.add_lockout(day, "", ts)
    store.add_lockout(day, "one", ts)
    store.add_lockout(day, "one", ts)  # kept once
    again = storage_module.SqliteFillStore(path, Mode.PAPER, "s", per_run=False)
    assert again.lockouts(day) == {"", "one"}
    assert again.lockouts(date(2026, 1, 7)) == frozenset()
    live = storage_module.SqliteFillStore(path, Mode.LIVE, "r", per_run=False)
    assert live.lockouts(day) == frozenset()


def made_up_order(tag: str, status: OrderStatus = OrderStatus.NEW) -> storage_module.StoredOrder:
    at = datetime(2026, 1, 6, 10, 0, tzinfo=EXCHANGE_TZ)
    return storage_module.StoredOrder(
        client_tag=tag, intent_id=f"intent-{tag}", intent_ts=at, strategy_id=StrategyId("one"),
        broker=BrokerName("simulated"), instrument_id=cash_id("NSE", "MADEUP"), side=Side.SELL,
        order_type=OrderType.LIMIT, limit_price=Decimal("10.05"), lots=2, quantity=130,
        lot_size=65, purpose="exit", status=status, filled_qty=0, broker_order_id=None,
        reason=None, created=at, updated=at,
    )


def test_an_order_keeps_its_latest_state_and_every_step_of_it(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    store = backtest_store(path, "a")
    new = made_up_order("TAG1")
    sent = replace(new, status=OrderStatus.SUBMITTED, broker_order_id="B-1")
    store.save_order(new)
    store.save_order(sent)
    assert backtest_store(path, "a").open_orders() == (sent,)
    assert backtest_store(path, "b").open_orders() == ()
    with sqlite3.connect(path) as db:
        rows = db.execute(
            "SELECT status, mode, run_id, intent_id, instrument_id FROM order_event ORDER BY seq"
        ).fetchall()
    db.close()
    assert [r[0] for r in rows] == ["NEW", "SUBMITTED"]
    assert rows[0][1:] == ("backtest", "a", "intent-TAG1", "NSE:MADEUP")


def test_a_finished_order_is_open_until_its_fills_are_in(tmp_path: Path) -> None:
    store = backtest_store(tmp_path / "fills.sqlite", "a")
    done = replace(made_up_order("TAG1", OrderStatus.FILLED), filled_qty=130)
    store.save_order(done)
    store.save_order(made_up_order("TAG2", OrderStatus.REJECTED))
    assert store.open_orders() == (done,)
    assert store.add_order_fill("TAG1", BrokerName("simulated"), "F1", 65) is True
    assert store.add_order_fill("TAG1", BrokerName("simulated"), "F1", 65) is False
    assert store.order_filled("TAG1") == 65
    store.add_order_fill("TAG1", BrokerName("simulated"), "F2", 65)
    assert store.open_orders() == ()


def test_reduce_only_is_kept_until_the_operator_clears_it(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    at = datetime(2026, 1, 6, 10, 0, tzinfo=EXCHANGE_TZ)
    store = backtest_store(path, "a")
    assert store.reduce_only_reason() is None
    store.set_reduce_only("made-up fault", at)
    store.set_reduce_only("a later one", at)
    assert backtest_store(path, "a").reduce_only_reason() == "made-up fault"
    assert store.clear_kill_recorded("made-up name", "made-up why", at) is True
    assert store.reduce_only_reason() is None
    [kept] = store.kill_clears()
    assert (kept.record.reason, kept.record.triggered_by) == ("made-up fault", "reduce_only")
    assert store.clear_kill_recorded("made-up name", "made-up why", at) is False
