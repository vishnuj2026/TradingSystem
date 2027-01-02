"""The local check of the features over stored bars (card P3-2). Every bar here is made up."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from tests.test_parquet import SPOT, record
from trading.core.calendar import load_calendar
from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent, FeatureValue
from trading.core.models import StoredBar
from trading.core.types import BarDataset, BrokerName, InstrumentKind, Timeframe
from trading.storage.parquet import ParquetMarketDataStore
from trading.tools import check_features

SESSIONS = """
kind: sessions
version: "1"
exchange: NSE
covers: {from: 2031-01-01, to: 2031-12-31}
weekend: [saturday, sunday]
regular: {open: "09:15", close: "15:30"}
holidays: []
special_sessions:
  - {date: 2031-01-08, kind: muhurat, open: "18:00", close: "19:00"}
"""
MON, TUE, MUHURAT, SATURDAY = (date(2031, 1, d) for d in (6, 7, 8, 11))
SOURCE = BrokerName("alpha")


def minutes(day: date, count: int, opens: int = 9, at_minute: int = 15) -> list[StoredBar]:
    start = datetime(day.year, day.month, day.day, opens, at_minute, tzinfo=EXCHANGE_TZ)
    out = []
    for n in range(count):
        close = Decimal(20000 + day.day * 10 + (n * 37) % 101)
        begin = start + timedelta(minutes=n)
        end = begin + timedelta(minutes=1)
        bar = BarEvent(
            ts=end, instrument_id=SPOT.instrument_id, timeframe=Timeframe("1m"), open=close,
            high=close + 3, low=close - 2, close=close, volume=0, start_ts=begin, end_ts=end,
            source=SOURCE,
        )
        out.append(StoredBar(bar, frozenset({SOURCE})))
    return out


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "config" / "calendars"
    folder.mkdir(parents=True)
    (folder / "sessions-NSE.yaml").write_text(SESSIONS, encoding="utf-8")
    store = ParquetMarketDataStore(tmp_path / "data" / "market")
    instruments = {SPOT.instrument_id: record("SPOT", kind=InstrumentKind.IDX)}
    for bars in (
        minutes(MON, 375),
        minutes(TUE, 374),  # one minute missing at the end: the last 5m bar is still made
        minutes(MUHURAT, 60, 18, 0),
        minutes(SATURDAY, 10),
    ):
        day = bars[0].bar.end_ts.date()
        store.write_bars(BarDataset.BROKER_HISTORY, day, bars, instruments)
    return tmp_path


def report(root: Path, days: int = 250) -> check_features.Report:
    return check_features.check(
        ParquetMarketDataStore(root / "data" / "market"),
        load_calendar(root / "config" / "calendars"),
        SPOT.instrument_id,
        "NSE",
        days,
    )


def test_counts_over_regular_sessions_only(root: Path) -> None:
    found = report(root)
    assert (found.days, found.left_out, found.bars) == (2, 2, 150)
    assert found.differences == {"sma(20)": 0, "ema(20)": 0, "atr(10)": 0, "supertrend(10,3)": 0}


def test_takes_the_last_days(root: Path) -> None:
    assert (report(root, days=1).days, report(root, days=1).bars) == (1, 75)


def test_prints_counts_and_no_price(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(check_features, "REPOSITORY", root)
    assert check_features.main(["--instrument", SPOT.instrument_id]) == 0
    printed = capsys.readouterr().out
    assert "2 days, 150 5m bars" in printed
    assert "sma(20): 0 bars differ" in printed
    assert "warm-up 50: trend differs on" in printed
    assert re.search(r"\d{5}", printed) is None  # every made-up price has five digits


def test_a_difference_is_counted_and_fails(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def wrong(bars: Sequence[BarEvent], period: int) -> list[Mapping[str, FeatureValue]]:
        return [{"value": None} for _ in bars]

    monkeypatch.setattr(check_features, "sma_series", wrong)
    monkeypatch.setattr(check_features, "REPOSITORY", root)
    assert check_features.main(["--instrument", SPOT.instrument_id]) == 1
    assert "sma(20): 131 bars differ" in capsys.readouterr().out


def test_reports_how_often_a_warm_up_gives_another_trend(root: Path) -> None:
    found = check_features.check(
        ParquetMarketDataStore(root / "data" / "market"),
        load_calendar(root / "config" / "calendars"),
        SPOT.instrument_id,
        "NSE",
        250,
        warmups=(75, 1000),
    )
    # Monday is all there is before Tuesday, so 75 bars of warm-up are the whole run.
    assert found.warmups == {75: (0, 75), 1000: (0, 0)}


def flat_or_rising(day: date, closes: Sequence[int]) -> list[BarEvent]:
    bars = []
    for stored, price in zip(minutes(day, len(closes)), closes, strict=True):
        close = Decimal(price)
        bars.append(replace(stored.bar, open=close, high=close + 1, low=close - 1, close=close))
    return bars


def test_a_short_warm_up_that_misses_the_rise_has_another_trend() -> None:
    rising = [20000 + 10 * n for n in range(30)]
    flat = [rising[-1]] * 40
    days = [flat_or_rising(MON, rising + flat), flat_or_rising(TUE, flat[:10])]
    differ, compared = check_features.warm_up_differences(days, 20)
    assert compared == 10 and differ == 10
    assert check_features.warm_up_differences(days, 70) == (0, 10)


def test_nothing_stored_is_an_error(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(check_features, "REPOSITORY", root)
    assert check_features.main(["--instrument", "NSE:NONE"]) == 1
    assert "no stored bars" in capsys.readouterr().out
