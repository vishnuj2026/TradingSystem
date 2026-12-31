"""The read-only day-to-day diff of the instrument list. All instruments here are made up."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from trading.core.clock import EXCHANGE_TZ
from trading.core.models import BrokerInstrument, InstrumentRecord
from trading.core.types import BrokerName, InstrumentKind, future_id
from trading.storage.sqlite import SqliteInstrumentStore, StorageError
from trading.tools import instrument_changes

ROOT = Path(__file__).resolve().parents[1]
D1, D2, D3 = date(2031, 3, 3), date(2031, 3, 4), date(2031, 3, 5)


def contract(
    underlying: str,
    day: date,
    *,
    expiry: date = date(2031, 3, 27),
    lot_size: int = 75,
    tick: str = "0.05",
    token: str = "1",
) -> InstrumentRecord:
    instrument_id = future_id("NFO", underlying, expiry)
    broker = BrokerInstrument(
        BrokerName("zerodha"), instrument_id, "NFO", underlying, token, lot_size, Decimal(tick)
    )
    return InstrumentRecord(
        instrument_id=instrument_id,
        kind=InstrumentKind.FUT,
        exchange="NFO",
        underlying=underlying,
        expiry=expiry,
        strike=None,
        opt_type=None,
        isin=None,
        lot_size=lot_size,
        tick_size=Decimal(tick),
        valid_from=day,
        valid_to=None,
        brokers=(broker,),
    )


def save(path: Path, day: date, records: list[InstrumentRecord], hour: int = 9) -> None:
    taken = datetime(day.year, day.month, day.day, hour, tzinfo=EXCHANGE_TZ)
    SqliteInstrumentStore(path).save([replace(r, valid_from=day) for r in records], taken)


def first_day() -> list[InstrumentRecord]:
    return [
        contract("NIFTY", D1),
        contract("BANKNIFTY", D1),
        contract("SENSEX", D1, expiry=D1),
        contract("MADEUPA", D1),
        contract("MADEUPB", D1),
        contract("MADEUPC", D1),
    ]


def second_day() -> list[InstrumentRecord]:
    return [
        contract("NIFTY", D2, lot_size=50),
        contract("BANKNIFTY", D2, token="2"),
        contract("MADEUPA", D2, tick="0.10"),
        contract("MADEUPB", D2),
        contract("MADEUPNEW", D2),
    ]


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = tmp_path / "instruments.sqlite"
    save(path, D1, first_day())
    save(path, D2, second_day())
    return path


def output(path: Path, capsys: pytest.CaptureFixture[str], code: int = 0) -> list[str]:
    assert instrument_changes.main(["--reference-db", str(path)]) == code
    return capsys.readouterr().out.splitlines()


def test_each_kind_of_change_is_counted(
    database: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert output(database, capsys) == [
        "2031-03-03: 6 listed; 2031-03-04: 5 listed",
        "new: 1 {'FUT': 1}; NIFTY, BANKNIFTY, SENSEX: 0",
        "gone, expired: 1 {'FUT': 1}; NIFTY, BANKNIFTY, SENSEX: 1",
        "    NFO:SENSEX:FUT:2031-03-03",
        "gone, not expired: 1 {'FUT': 1}; NIFTY, BANKNIFTY, SENSEX: 0",
        "lot size changed: 1 {'FUT': 1}; NIFTY, BANKNIFTY, SENSEX: 1",
        "    NFO:NIFTY:FUT:2031-03-27",
        "tick size changed: 1 {'FUT': 1}; NIFTY, BANKNIFTY, SENSEX: 0",
        "token changed: 1 {'FUT': 1}; NIFTY, BANKNIFTY, SENSEX: 1",
        "    NFO:BANKNIFTY:FUT:2031-03-27",
    ]


def test_the_latest_snapshot_of_each_of_the_two_last_days_is_compared(
    database: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    save(database, D3, first_day()[:1], hour=9)
    save(database, D3, second_day(), hour=10)  # this one counts
    lines = output(database, capsys)
    assert lines[0] == "2031-03-04: 5 listed; 2031-03-05: 5 listed"
    assert all(": 0 {}" in line for line in lines[1:])


def test_at_most_five_ids_are_named(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "i.sqlite"
    many = [contract("NIFTY", D1, expiry=date(2031, 4, n)) for n in range(1, 9)]
    save(path, D1, [contract("MADEUPA", D1)])
    save(path, D2, [contract("MADEUPA", D2), *many])
    lines = output(path, capsys)
    assert lines[1] == "new: 8 {'FUT': 8}; NIFTY, BANKNIFTY, SENSEX: 8"
    assert [line for line in lines if line.startswith("    ")] == [
        f"    NFO:NIFTY:FUT:2031-04-0{n}" for n in range(1, 6)
    ]


@pytest.mark.parametrize("days", [0, 1])
def test_fewer_than_two_days_is_said(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], days: int
) -> None:
    path = tmp_path / "i.sqlite"
    if days:
        save(path, D1, first_day(), hour=9)
        save(path, D1, first_day(), hour=10)
    else:
        path.touch()
        SqliteInstrumentStore(path).listed_count()  # gives the empty file the tables
    assert output(path, capsys, code=1) == ["two days of snapshots are needed"]


def test_a_missing_database_is_reported_and_not_created(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "none" / "i.sqlite"
    (line,) = output(path, capsys, code=1)
    assert line.startswith("error: cannot read i.sqlite")
    assert not path.parent.exists()


def test_the_database_is_not_changed(
    database: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = database.read_bytes()
    output(database, capsys)
    assert database.read_bytes() == before


def test_the_default_database_is_the_one_the_login_command_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(instrument_changes, "REPOSITORY", tmp_path)
    path = tmp_path / "data" / "reference" / "instruments.sqlite"
    save(path, D1, first_day())
    save(path, D2, second_day())
    assert instrument_changes.main([]) == 0
    assert capsys.readouterr().out.startswith("2031-03-03: 6 listed")


def test_it_runs_as_a_module(database: Path) -> None:
    command = [sys.executable, "-m", "trading.tools.instrument_changes"]
    done = subprocess.run(
        [*command, "--reference-db", str(database)], cwd=ROOT, capture_output=True, text=True
    )
    assert done.returncode == 0
    assert done.stdout.startswith("2031-03-03: 6 listed")
    assert done.stderr == ""


def test_the_store_lists_its_snapshots_and_underlyings(database: Path) -> None:
    store = SqliteInstrumentStore(database, read_only=True)
    taken = [at.astimezone(EXCHANGE_TZ).date() for _, at in store.snapshots()]
    assert taken == [D1, D2]
    assert "MADEUPNEW" in store.underlyings()


def test_the_store_queries_refuse_a_missing_database(tmp_path: Path) -> None:
    store = SqliteInstrumentStore(tmp_path / "i.sqlite", read_only=True)
    for query in (store.snapshots, store.underlyings):
        with pytest.raises(StorageError):
            query()
