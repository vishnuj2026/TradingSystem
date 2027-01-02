"""The history store write, P2-6 step B. Every row, price and holiday here is made up."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from tests.test_history_parser import HOLIDAY, MON, TUE, Tree, full_day, row
from tests.test_parquet import record
from trading.core.models import InstrumentRecord, StoredBar
from trading.core.types import BarDataset, BrokerName, InstrumentId, InstrumentKind, Timeframe
from trading.storage.parquet import ParquetMarketDataStore
from trading.storage.sqlite import SqliteInstrumentStore
from trading.tools import history_store, import_history
from trading.tools.import_history import INDICES

from tests.test_hub import at  # isort: skip

M1 = Timeframe("1m")
SNAPSHOT = at(9, 0)
VIX_BAD_DAY = date(2018, 12, 10)  # in a known refused range of INDIAVIX


def index_records() -> list[InstrumentRecord]:
    """As a snapshot of today: listed from a day long after the history."""
    return [
        replace(
            record(i.instrument_id, i.underlying, InstrumentKind.IDX, exchange=i.exchange),
            valid_from=SNAPSHOT.date(),
        )
        for i in INDICES
    ]


class Stored(Tree):
    def __init__(self, root: Path, records: Sequence[InstrumentRecord] | None = None) -> None:
        super().__init__(root)
        SqliteInstrumentStore(root / "data" / "reference" / "instruments.sqlite").save(
            index_records() if records is None else list(records), SNAPSHOT
        )
        self.market = root / "data" / "market"

    def save_all(self) -> None:
        for name in ("NIFTY50", "INDIAVIX", "SENSEX"):
            self.save([row(MON, "09:15"), row(MON, "09:16")], MON, MON, name=name)

    def store_them(self, *argv: str) -> tuple[int, str]:
        lines: list[str] = []
        code = history_store.run(argv, root=self.root, show=lines.append)
        return code, "\n".join(lines)

    def bars(self, day: date, name: str = "NSE:NIFTY50") -> list[StoredBar]:
        store = ParquetMarketDataStore(self.market)
        return list(store.read_bars(BarDataset.BROKER_HISTORY, day, [InstrumentId(name)], M1))


@pytest.fixture
def tree(tmp_path: Path) -> Stored:
    return Stored(tmp_path)


def test_validated_days_become_broker_history_bars(tree: Stored) -> None:
    tree.save_all()

    code, out = tree.store_them()

    assert code == 0, out
    first, second = tree.bars(MON)
    bar = first.bar
    assert (bar.end_ts, bar.ts) == (bar.start_ts + timedelta(minutes=1), bar.end_ts)
    assert f"{bar.start_ts:%Y-%m-%d %H:%M}" == "2031-01-06 09:15"
    assert (bar.source, bar.is_backfill, bar.volume) == (BrokerName("zerodha"), True, 0)
    assert first.sources == frozenset({BrokerName("zerodha")})
    assert (bar.open, bar.close) == (Decimal("100.05"), Decimal("100.75"))
    assert second.bar.start_ts == bar.end_ts
    assert len(tree.bars(MON, "NSE:INDIAVIX")) == len(tree.bars(MON, "BSE:SENSEX")) == 2
    assert not ParquetMarketDataStore(tree.market).trade_dates(BarDataset.BUILT)
    for name in ("NIFTY50", "INDIAVIX", "SENSEX"):
        assert f"{name}: days written: 1, bars: 2, replaced: 0" in out


def test_refused_days_known_or_new_are_not_written(tree: Stored) -> None:
    bad = row(TUE, "09:15", 100, 90, 99, 100)  # high below open
    tree.save([row(MON), bad, row(TUE, "09:16")], MON, TUE)
    tree.save([row(MON)], MON, MON, name="SENSEX")
    known = row(VIX_BAD_DAY, "09:15", 100, 90, 99, 100)
    tree.save([known], VIX_BAD_DAY, VIX_BAD_DAY, name="INDIAVIX")

    code, out = tree.store_them()

    assert code == 1  # a new refused day
    assert len(tree.bars(MON)) == 1
    assert tree.bars(TUE) == [] and tree.bars(VIX_BAD_DAY, "NSE:INDIAVIX") == []
    assert "NIFTY50: days not written (refused): 1 (known: 0, new: 1)" in out
    assert "INDIAVIX: days not written (refused): 1 (known: 1, new: 0)" in out


def test_a_day_the_calendar_does_not_explain_is_not_written(tree: Stored) -> None:
    tree.save_all()
    tree.save([row(HOLIDAY, "09:15")], HOLIDAY, HOLIDAY)
    tree.save([row(TUE, "09:15"), row(TUE, "15:30")], TUE, TUE)  # one candle too late

    code, out = tree.store_them()

    assert code == 0, out
    assert tree.bars(HOLIDAY) == [] and tree.bars(TUE) == []
    assert len(tree.bars(MON)) == 2
    assert "NIFTY50: days written: 1, bars: 2, replaced: 0" in out
    assert "NIFTY50: days not written (the calendar does not explain them): 2" in out


def test_storing_again_changes_nothing(tree: Stored) -> None:
    tree.save_all()
    tree.save(full_day(TUE), TUE, TUE)
    tree.store_them()
    before = (tree.bars(MON), tree.bars(TUE))

    code, out = tree.store_them()

    assert code == 0, out
    assert (tree.bars(MON), tree.bars(TUE)) == before
    assert "NIFTY50: days written: 2, bars: 377, replaced: 377" in out
    assert len(list(tree.market.rglob("*.parquet"))) == 4


def test_a_day_is_not_made_smaller_unless_allowed(tree: Stored) -> None:
    tree.save_all()
    tree.store_them()
    tree.save([row(MON, "09:15")], MON, MON)  # the same range, fetched again with less

    code, out = tree.store_them()

    assert code == 1
    assert len(tree.bars(MON)) == 2
    assert "NIFTY50: stopped at 2031-01-06" in out and "--allow-shrink" in out

    code, out = tree.store_them("--allow-shrink")
    assert code == 0, out
    assert len(tree.bars(MON)) == 1


def test_only_counts_are_printed(tree: Stored) -> None:
    tree.save_all()
    tree.save([row(TUE, "09:15", 54321, 54329, 54311, 54322)], TUE, TUE)

    _, out = tree.store_them()

    assert not any(text in out for text in ("54321", "54329", "100.05", "101.5"))


def test_an_index_without_files_fails_the_run_and_the_others_are_written(tree: Stored) -> None:
    tree.save([row(MON)], MON, MON)

    code, out = tree.store_them()

    assert code == 1
    assert "INDIAVIX: no files" in out
    assert len(tree.bars(MON)) == 1


def test_an_index_missing_from_the_reference_database_writes_nothing(tmp_path: Path) -> None:
    tree = Stored(tmp_path, index_records()[:2])
    tree.save_all()

    code, out = tree.store_them()

    assert code == 1
    assert out == "error: IndexNotInDatabase"
    assert not tree.market.exists()


def test_an_argument_is_refused_without_being_repeated(tree: Stored) -> None:
    code, out = tree.store_them("--token", "s3cr3t")

    assert code == 1
    assert out == "error: BadArguments"


def test_the_history_command_stores_without_logging_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[list[str]] = []

    def run(argv: Sequence[str], **_kwargs: object) -> int:
        seen.append(list(argv))
        return 7

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("no credentials and no network for a store")

    monkeypatch.setattr(history_store, "run", run)
    monkeypatch.setattr(import_history, "EnvSecretsProvider", refuse)
    monkeypatch.setattr(import_history, "ConsoleTerminal", refuse)
    monkeypatch.setattr(sys, "argv", ["import_history", "store", "--allow-shrink"])

    assert import_history.main() == 7
    assert seen == [["--allow-shrink"]]
