"""The four v1 features over stored 1m history, bar by bar and as a series (card P3-2).

    python -m trading.tools.check_features [--instrument NSE:NIFTY50] [--days 250] [--config FILE]

Builds 5m bars from the stored 1m bars of the last regular sessions with the hub's own bar builder
and counts the bars on which the two forms differ. Muhurat and drill days are left out (decision
86). It does not compare with the reference in `tests/`.

It also reports how much the warm-up length matters (card P3-4): on how many 5m bars of a day
supertrend(10,3), started on only the last N bars before the day, has another trend than when it
runs through all of them. That does not change the exit code.

Printed: counts only, never a price. It
reads the market data store and the calendar; no credentials, no network.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from trading.core.calendar import CalendarError, load_calendar
from trading.core.config import ConfigError, StorageConfig, load_config
from trading.core.events import BarEvent, FeatureValue
from trading.core.interfaces import Calendar, MarketDataStore
from trading.core.models import TradingSession
from trading.core.types import BarDataset, InstrumentId, SessionKind, Timeframe
from trading.features.base import FeatureBase
from trading.features.library.atr import Atr, atr_series
from trading.features.library.ema import Ema, ema_series
from trading.features.library.sma import Sma, sma_series
from trading.features.library.supertrend import Supertrend, supertrend_series
from trading.hub.bar_builder import MINUTE_BARS, BarBuilder
from trading.storage.parquet import ParquetMarketDataStore
from trading.storage.sqlite import StorageError

REPOSITORY = Path(__file__).resolve().parents[3]
FIVE = Timeframe("5m")
WARMUPS = (50, 100, 200, 500)

Values = list[Mapping[str, FeatureValue]]


@dataclass(frozen=True, slots=True)
class Report:
    days: int
    left_out: int  # stored days with no regular session
    bars: int  # 5m
    differences: Mapping[str, int]  # feature -> bars on which the two forms differ
    warmups: Mapping[int, tuple[int, int]]  # length -> (bars with another trend, bars compared)


def warm_up_differences(days: Sequence[Sequence[BarEvent]], length: int) -> tuple[int, int]:
    """Over the days with `length` bars before them, oldest day first."""
    bars = [bar for day in days for bar in day]
    through = supertrend_series(bars, 10, Decimal(3))
    start = differ = compared = 0
    for day in days:
        end = start + len(day)
        if start >= length:
            fresh = supertrend_series(bars[start - length : end], 10, Decimal(3))[length:]
            differ += sum(
                a["trend"] != b["trend"] for a, b in zip(fresh, through[start:end], strict=True)
            )
            compared += len(day)
        start = end
    return differ, compared


def _five_minute(session: TradingSession, minutes: Sequence[BarEvent]) -> list[BarEvent]:
    builder = BarBuilder(session, [FIVE])
    closed = [item for bar in minutes for item in builder.on_bar(bar)]
    closed.extend(builder.close_due(session.close))
    return [item.bar for item in closed if item.bar.timeframe == FIVE]


def _bar_by_bar(bars: Sequence[BarEvent]) -> dict[str, Values]:
    sma, ema, atr = Sma(20), Ema(20), Atr(10)
    trend = Supertrend(10, Decimal(3))
    found: dict[str, Values] = {f.label: [] for f in (sma, ema, atr, trend)}
    alone: tuple[FeatureBase, ...] = (sma, ema, atr)
    for bar in bars:
        for feature in alone:
            found[feature.label].append(feature.update(bar, {}))
        found[trend.label].append(trend.update(bar, {atr.label: found[atr.label][-1]}))
    return found


def check(
    store: MarketDataStore,
    calendar: Calendar,
    instrument_id: InstrumentId,
    exchange: str,
    days: int,
    warmups: Sequence[int] = WARMUPS,
) -> Report:
    taken: list[list[BarEvent]] = []  # newest day first
    left_out = 0
    stored: Sequence[date] = store.trade_dates(BarDataset.BROKER_HISTORY)
    for day in reversed(stored):
        if len(taken) == days:
            break
        found = store.read_bars(
            BarDataset.BROKER_HISTORY, day, {instrument_id}, Timeframe(MINUTE_BARS)
        )
        minutes = [each.bar for each in found]
        if not minutes:
            continue
        session = calendar.session(exchange, day)
        if session is None or session.kind is not SessionKind.REGULAR:
            left_out += 1
            continue
        taken.append(_five_minute(session, minutes))
    bars = [bar for day_bars in reversed(taken) for bar in day_bars]
    series = {
        "sma(20)": sma_series(bars, 20),
        "ema(20)": ema_series(bars, 20),
        "atr(10)": atr_series(bars, 10),
        "supertrend(10,3)": supertrend_series(bars, 10, Decimal(3)),
    }
    one_by_one = _bar_by_bar(bars)
    differences = {
        label: sum(a != b for a, b in zip(one_by_one[label], values, strict=True))
        for label, values in series.items()
    }
    oldest_first = taken[::-1]
    by_length = {length: warm_up_differences(oldest_first, length) for length in warmups}
    return Report(len(taken), left_out, len(bars), differences, by_length)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m trading.tools.check_features")
    parser.add_argument("--instrument", default="NSE:NIFTY50")
    parser.add_argument("--exchange", default="NSE", help="whose session hours apply")
    parser.add_argument("--days", type=int, default=250, help="regular sessions, newest first")
    parser.add_argument("--config", type=Path, help="a run config, for the storage paths")
    args = parser.parse_args(argv)
    try:
        storage, calendar_dir = StorageConfig(), "config/calendars"
        if args.config is not None:
            config = load_config(args.config)
            storage, calendar_dir = config.storage, config.calendar_dir
        report = check(
            ParquetMarketDataStore(REPOSITORY / storage.market_data),
            load_calendar(REPOSITORY / calendar_dir),
            InstrumentId(args.instrument),
            args.exchange,
            args.days,
        )
    except (ConfigError, CalendarError, StorageError) as error:
        print(f"error: {error}")
        return 1
    if not report.bars:
        print("error: no stored bars of this instrument on a regular session")
        return 1
    print(f"{report.days} days, {report.bars} 5m bars; {report.left_out} stored days left out")
    for label, count in report.differences.items():
        print(f"{label}: {count} bars differ")
    for length, (differ, compared) in report.warmups.items():
        print(f"warm-up {length}: trend differs on {differ} of {compared} 5m bars")
    return 1 if any(report.differences.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
