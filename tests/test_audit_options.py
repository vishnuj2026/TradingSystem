"""The option data audit (card A-1). Every row, price and date here is made up."""

from __future__ import annotations

import zipfile
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from tests.test_parquet import record
from trading.core.calendar import load_calendar
from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent
from trading.core.models import StoredBar
from trading.core.types import BarDataset, BrokerName, InstrumentId, InstrumentKind, Timeframe
from trading.storage.parquet import ParquetMarketDataStore
from trading.tools import audit_options as audit

CALENDAR = {
    "sessions-NSE.yaml": """
kind: sessions
version: "1"
exchange: NSE
covers: {from: 2031-01-01, to: 2031-12-31}
weekend: [saturday, sunday]
regular: {open: "09:15", close: "15:30"}
holidays: [2031-01-23]
""",
    "expiry-NIFTY.yaml": """
kind: expiry_rules
version: "1"
underlying: NIFTY
exchange: NSE
rules:
  - {effective_from: 2031-01-01, weekly: thursday, monthly: thursday}
""",
}
DAY = date(2031, 1, 8)
EXPIRY = date(2031, 1, 9)
HEADER = "Date,Timestamp,Open,High,Low,Close,Volume,OI,Ticker"
SPOT = InstrumentId("NSE:NIFTY50")


def close_at(minute: int) -> Decimal:
    """The stored close of the candle starting `minute` minutes after 09:15."""
    return Decimal("20010.35") + Decimal("0.05") * ((minute * minute * 7) % 97)


def row(
    day: date,
    minute: int,
    prices: Sequence[Decimal | str],
    volume: int,
    oi: int,
    ticker: str,
    second: int = 0,
) -> str:
    moment = datetime(day.year, day.month, day.day, 9, 15) + timedelta(minutes=minute)
    stamp = f"{moment:%d-%m-%Y %H:%M}:{second:02d}"
    return ",".join([day.isoformat(), stamp, *map(str, prices), str(volume), str(oi), ticker])


def option_rows(strike: int, side: str, minutes: Sequence[int], day: date = DAY) -> list[str]:
    ticker = f"NIFTY09JAN31{side}{strike}"
    rows = []
    for minute in minutes:
        premium = Decimal("100.05")
        if side == "CE":
            premium = max(premium + close_at(minute) - strike, Decimal("0.05"))
        rows.append(row(day, minute, [premium] * 4, 150, 750 + 75 * (minute // 3), ticker))
    return rows


def spot_rows(minutes: Sequence[int]) -> list[str]:
    """Sampled values: each equals the close of the candle ending at the stamp."""
    return [row(DAY, m, [close_at(m - 1)] * 4, 0, 0, "Nifty 50") for m in minutes]


def write_zip(path: Path, members: dict[str, list[str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name, rows in members.items():
            archive.writestr(name, "\n".join([HEADER, *rows]) + "\n")
    return path


def clean_members() -> dict[str, list[str]]:
    members = {
        f"{strike}{side}_20310109.csv": option_rows(strike, side, range(10))
        for strike in (20000, 20050, 22000)
        for side in ("CE", "PE")
    }
    members["nifty_spot.csv"] = spot_rows(range(-8, 10))
    return members


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "config" / "calendars"
    folder.mkdir(parents=True)
    for name, text in CALENDAR.items():
        (folder / name).write_text(text, encoding="utf-8")
    store = ParquetMarketDataStore(tmp_path / "data" / "market")
    source = BrokerName("alpha")
    bars = []
    for minute in range(375):
        start = datetime(2031, 1, 8, 9, 15, tzinfo=EXCHANGE_TZ) + timedelta(minutes=minute)
        end = start + timedelta(minutes=1)
        close = close_at(minute)
        bar = BarEvent(
            ts=end, instrument_id=SPOT, timeframe=Timeframe("1m"), open=close, high=close + 5,
            low=close - 5, close=close, volume=0, start_ts=start, end_ts=end, source=source,
        )
        bars.append(StoredBar(bar, frozenset({source})))
    instruments = {SPOT: record(SPOT, kind=InstrumentKind.IDX)}
    store.write_bars(BarDataset.BROKER_HISTORY, DAY, bars, instruments)
    write_zip(tmp_path / "options" / "inner" / "20310109.zip", clean_members())
    return tmp_path


def run(root: Path, path: Path | None = None) -> audit.Audit:
    return audit.audit_zip(
        path or root / "options" / "inner" / "20310109.zip",
        audit.stored_minutes(ParquetMarketDataStore(root / "data" / "market")),
        load_calendar(root / "config" / "calendars"),
    )


def test_layout_strikes_and_units(root: Path) -> None:
    found = run(root)
    assert found.expiry == EXPIRY
    assert found.strikes == (Decimal(20000), Decimal(20050), Decimal(22000))
    assert (found.counts["option_files"], found.counts["spot_files"]) == (6, 1)
    assert (found.volume_gcd, found.oi_gcd) == (150, 75)
    assert found.counts["rows"] == 60
    assert found.counts["volume_div_25"] == 60 and found.counts["volume_div_65"] == 0
    assert found.tickers == {"ddMMMyy CE/PE": 60}
    assert found.option_days == {DAY}
    quality = ("duplicate", "out_of_order", "high_below_low", "not_positive", "ticker_mismatch",
               "after_expiry", "outside_session", "bad_row", "outside_high_low", "other_members")
    assert [found.counts[name] for name in quality] == [0] * len(quality)
    # 10 of 375 minutes are there; 22000 is far from the money, the others near.
    counts = found.counts
    assert (counts["near_d0_6_expected"], counts["near_d0_6_missing"]) == (1500, 1460)
    assert (counts["far_d0_6_expected"], counts["far_d0_6_missing"]) == (750, 730)
    assert (counts["near_d0_6_strike_days"], counts["near_d0_6_absent_days"]) == (4, 0)
    assert found.counts["oi_pairs"] == 54 and found.counts["oi_changed"] == 18
    assert found.oi_gaps == {3: 12}


def test_the_spot_file_against_stored_candles(root: Path) -> None:
    found = run(root)
    assert found.counts["spot_rows"] == 18
    assert found.counts["spot_pre_open"] == 8
    assert (found.counts["spot_flat"], found.counts["spot_zero_volume"]) == (18, 18)
    assert found.counts["spot_compared"] == 9  # 09:16 to 09:24 have a candle on both sides
    assert found.counts["spot_eq_close_ending"] == 9
    assert found.counts["spot_eq_open_starting"] == 0


def test_parity_picks_the_shift_that_fits(root: Path) -> None:
    found = run(root)
    assert found.parity is not None
    assert found.parity.samples == 9  # 09:16 to 09:24: a candle one before and one after
    assert found.parity.best_shift == 0
    assert found.parity.fit[0] == 0 and found.parity.median[0] == 0
    assert found.parity.fit[-1] > 0 and found.parity.fit[1] > 0


def test_each_fault_is_counted(root: Path) -> None:
    ticker = "NIFTY09JAN31CE20000"
    faults = [
        row(DAY, -5, ["10", "11", "9", "10"], 75, 75, ticker),  # 09:10
        row(DAY, 0, ["10", "11", "9", "10"], 75, 75, ticker),
        row(DAY, 0, ["10", "11", "9", "10"], 75, 75, ticker),  # duplicate
        row(DAY, 2, ["10", "8", "9", "10"], 75, 75, ticker),  # high below low
        row(DAY, 1, ["10", "11", "9", "12"], 75, 75, ticker),  # out of order, close outside
        row(DAY, 3, ["0", "11", "0", "10"], 75, 75, ticker),  # not positive
        row(DAY, 4, ["10", "11", "9", "10"], 75, 75, "NIFTY09JAN31PE20000"),  # wrong ticker
        row(DAY, 5, ["10", "11", "9", "10"], -75, 75, ticker),
        row(DAY, 5, ["10", "11", "9", "10"], 75, -75, ticker),  # a duplicate that differs
        row(date(2031, 1, 10), 0, ["10", "11", "9", "10"], 75, 75, ticker),  # after expiry
        row(date(2031, 1, 11), 0, ["10", "11", "9", "10"], 75, 75, ticker),  # a Saturday
        "not,a,row",
    ]
    members = {"20000CE_20310109.csv": faults, "notes.txt": []}
    found = run(root, write_zip(root / "bad" / "20310109.zip", members))
    counts = found.counts
    assert (counts["duplicate"], counts["duplicate_differing"]) == (2, 1)
    assert (counts["negative_volume"], counts["negative_oi"]) == (1, 1)
    assert found.off_minutes == {9 * 60 + 10: 1}
    assert found.other_names == {"notes.txt": 1}
    assert counts["out_of_order"] == 1
    assert counts["high_below_low"] == 1
    assert counts["outside_high_low"] >= 1
    assert counts["not_positive"] == 1
    assert counts["ticker_mismatch"] == 1
    assert counts["outside_session"] == 1
    assert counts["after_expiry"] == 2
    assert counts["no_session_day"] == 1
    assert counts["bad_row"] == 1
    assert counts["other_members"] == 1


def test_two_zips_are_compared_row_by_row(root: Path) -> None:
    first = root / "options" / "inner" / "20310109.zip"
    members = clean_members()
    members["20000PE_20310109.csv"] = option_rows(20000, "PE", range(5))
    second = write_zip(root / "other" / "20310110.zip", members)
    assert audit.compare(first, second) == (55, 55)


def test_expected_expiries_move_for_a_holiday(root: Path) -> None:
    calendar = load_calendar(root / "config" / "calendars")
    found = audit.expected_expiries(calendar, date(2031, 1, 1), date(2031, 1, 31))
    assert found == {
        date(2031, 1, 2): "weekly", date(2031, 1, 9): "weekly", date(2031, 1, 16): "weekly",
        date(2031, 1, 22): "weekly", date(2031, 1, 30): "monthly",
    }


def test_main_prints_no_price_and_leaves_the_data_alone(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(audit, "REPOSITORY", root)
    before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in (root / "options").rglob("*")}
    tables = root / "tables.md"
    assert audit.main(["--data", "options", "--jobs", "1", "--tables", str(tables)]) == 0
    printed = capsys.readouterr().out + tables.read_text(encoding="utf-8")
    assert "2031-01-09" in printed
    for price in ("100.05", "20010", "20011", "20012"):
        assert price not in printed
    after = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in (root / "options").rglob("*")}
    assert after == before


def test_no_data_is_an_error(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(audit, "REPOSITORY", root)
    assert audit.main(["--data", "nowhere"]) == 1
    assert "no zips" in capsys.readouterr().out


def test_a_strike_that_drops_out_is_counted(root: Path) -> None:
    next_day = date(2031, 1, 9)
    members = clean_members()
    members["20000CE_20310109.csv"] += option_rows(20000, "CE", range(10), next_day)
    found = run(root, write_zip(root / "two" / "20310109.zip", members))
    # Two days: five of the six files have nothing on the second.
    assert found.counts["strike_days_since_first"] == 12
    assert found.counts["strike_days_without_data"] == 5
    assert found.band is not None and found.band[0] < 0 < found.band[1]
