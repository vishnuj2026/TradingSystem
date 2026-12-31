"""Parse, guard and save one instrument snapshot (card P1-10, step B). All rows are made up."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

import pytest

from trading.core.clock import EXCHANGE_TZ
from trading.core.models import InstrumentSnapshot
from trading.instruments import refresh
from trading.instruments.loaders.zerodha import COLUMNS, EXCHANGES, IndexLink, LoadError
from trading.storage.sqlite import SqliteInstrumentStore, StorageError

DAY1 = datetime(2031, 3, 3, 8, 0, tzinfo=EXCHANGE_TZ)
DAY2 = datetime(2031, 3, 4, 8, 0, tzinfo=EXCHANGE_TZ)
LINKS = (IndexLink("NSE", "MADE UP INDEX", "MADEUPIDX", "MADEUPIDX"),)


def dumps(counts: Mapping[str, int] | None = None) -> dict[str, bytes]:
    """Five made-up equities (BSE and NSE) or futures (NFO and BFO) per exchange."""
    wanted = {**dict.fromkeys(EXCHANGES, 5), **(counts or {})}
    files = {}
    for number, exchange in enumerate(EXCHANGES, start=1):
        lines = [",".join(COLUMNS)]
        for i in range(wanted[exchange]):
            token = number * 1000 + i
            if exchange in ("NSE", "BSE"):
                lines.append(f"{token},1,CO{i},CO{i},0,,0,0.05,1,EQ,{exchange},{exchange}")
            else:
                lines.append(
                    f"{token},1,X{i},UNDER{i},0,2031-03-27,0,0.05,10,FUT,{exchange}-FUT,{exchange}"
                )
        files[exchange] = ("\n".join(lines) + "\n").encode()
    return files


@pytest.fixture
def store(tmp_path: Path) -> SqliteInstrumentStore:
    return SqliteInstrumentStore(tmp_path / "instruments.sqlite")


def latest(store: SqliteInstrumentStore) -> InstrumentSnapshot:
    names = ["MADEUPIDX", *(f"CO{i}" for i in range(5)), *(f"UNDER{i}" for i in range(5))]
    return store.load(None, names)


def test_one_snapshot_is_saved(store: SqliteInstrumentStore) -> None:
    done = refresh.refresh(dumps(), DAY1, LINKS, store)
    assert done.records == 20
    snapshot = latest(store)
    assert snapshot.snapshot_id == done.snapshot_id
    assert len(snapshot.records) == 20
    assert {record.valid_from for record in snapshot.records} == {DAY1.date()}


@pytest.mark.parametrize("exchange", EXCHANGES)
def test_an_exchange_with_no_usable_row_saves_nothing(
    store: SqliteInstrumentStore, exchange: str
) -> None:
    files = dumps()
    files[exchange] = files[exchange].replace(f",{exchange}\n".encode(), b",ELSEWHERE\n")
    with pytest.raises(refresh.EmptyExchange, match=exchange):
        refresh.refresh(files, DAY1, LINKS, store)
    assert store.listed_count() is None


def test_a_file_with_a_header_only_saves_nothing(store: SqliteInstrumentStore) -> None:
    with pytest.raises(LoadError):
        refresh.refresh(dumps({"BFO": 0}), DAY1, LINKS, store)
    assert store.listed_count() is None


def test_exactly_the_allowed_drop_is_saved(store: SqliteInstrumentStore) -> None:
    refresh.refresh(dumps(), DAY1, LINKS, store)
    done = refresh.refresh(dumps({"NSE": 1}), DAY2, LINKS, store)  # 20 to 16
    assert done.records == 16
    assert store.listed_count() == 16


def test_a_larger_drop_is_refused_and_the_snapshot_stays(store: SqliteInstrumentStore) -> None:
    refresh.refresh(dumps(), DAY1, LINKS, store)
    before = latest(store)
    with pytest.raises(refresh.CountDropped):
        refresh.refresh(dumps({"NSE": 1, "BSE": 4}), DAY2, LINKS, store)  # 20 to 15
    assert latest(store) == before


def test_the_limit_is_one_fifth() -> None:
    assert str(refresh.MAX_COUNT_DROP) == "0.20"


def test_too_many_rejected_rows_save_nothing(store: SqliteInstrumentStore) -> None:
    files = dumps()
    files["NSE"] += b"notatoken,1,BAD,BAD,0,,0,0.05,1,EQ,NSE,NSE\n"
    with pytest.raises(LoadError):
        refresh.refresh(files, DAY1, LINKS, store)
    assert store.listed_count() is None


def test_a_failed_save_leaves_the_earlier_snapshot(store: SqliteInstrumentStore) -> None:
    refresh.refresh(dumps(), DAY2, LINKS, store)
    before = latest(store)
    with pytest.raises(StorageError):
        refresh.refresh(dumps(), DAY1, LINKS, store)  # earlier than the latest
    assert latest(store) == before


def test_a_linked_index_that_is_not_listed_is_warned_about_once(
    store: SqliteInstrumentStore, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    refresh.refresh(dumps(), DAY1, LINKS, store)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "NSE MADE UP INDEX" in warnings[0]
    assert len(caplog.records) == 2  # and one summary, nothing per row
