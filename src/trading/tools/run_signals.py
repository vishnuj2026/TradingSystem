"""The Supertrend strategy over stored history, with no orders (card P4-3).

    python -m trading.tools.run_signals --config FILE [--from DATE] [--to DATE] [--flips DATE ...]

The config holds one strategy of type `supertrend`. Of the file, only the strategy, storage,
calendar, hub and feature settings are used: the run is always a backtest on the simulated broker,
with no credentials. The stored 1m bars of the
regular sessions are replayed through the engine, with the days before as warm-up; Muhurat and
drill days are left out (decision 74). A stand-in book fills every intent at once, and what it was
asked for is compared with a separate calculation, the order of the signals of one time included:
an exit comes before the entry of the same bar.

That calculation is the plain code below. It imports nothing from `features` or `strategies`: its
own 5m bars, Supertrend and rules (spec 5.8, card P4-2). It starts on the same bars as the engine's
warm-up does, since a Supertrend depends on where it started.

Printed: counts, dates and times, never a price. The run's signals are written to
data/signals/signals.csv. It reads the market data store and the calendar; no credentials, no
network. The exit code is 0 only if the two lists are equal.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

from trading.app.engine import RunStatus, build_engine
from trading.app.profiles import ProfileError
from trading.core.calendar import CalendarError, load_calendar
from trading.core.clock import EXCHANGE_TZ
from trading.core.config import (
    BrokerConfig,
    ConfigError,
    FeedConfig,
    RunConfig,
    load_config,
)
from trading.core.events import OrderIntent
from trading.core.interfaces import Calendar, MarketDataStore
from trading.core.log_setup import configure_logging
from trading.core.models import Position, StoredBar, TradingSession
from trading.core.types import (
    BarDataset,
    BrokerName,
    InstrumentId,
    Mode,
    OptionType,
    SessionKind,
    Side,
    StrategyId,
    Timeframe,
)
from trading.feeds.replay import ReplayError, stored_bars
from trading.storage.parquet import ParquetMarketDataStore
from trading.storage.sqlite import StorageError

REPOSITORY = Path(__file__).resolve().parents[3]
EXCHANGE = "NSE"  # whose sessions a replay uses
STRATEGY_TYPE = "supertrend"
OUTPUT = Path("data") / "signals" / "signals.csv"
_MINUTE = timedelta(minutes=1)
_DAY = timedelta(days=1)


class RunError(Exception):
    """The run cannot be made. The message holds no price."""


@dataclass(frozen=True, slots=True)
class Signal:
    ts: datetime  # the end of the signal bar
    action: str  # entry or exit
    side: str  # BUY or SELL
    option_type: str  # CE or PE


@dataclass(frozen=True, slots=True)
class Report:
    days: tuple[date, ...]  # replayed, oldest first
    left_out: int  # stored days in the range with no regular session
    bars: int  # 5m, or whatever the timeframe, of the replayed days
    warm_bars: int  # of the days before
    ran: tuple[Signal, ...]  # what the engine's strategy asked for, in the order asked
    expected: tuple[Signal, ...]  # the separate calculation
    flips: tuple[tuple[datetime, int], ...]  # the separate calculation's: time, new trend
    failed: bool  # the engine did not finish


# --- The stand-in book --------------------------------------------------------------------------


class StandInBook:
    """Every intent is filled at once, whole. It is the strategy's portfolio, and holds no price.

    It hides what real orders do: rejects, partial fills and delays.
    """

    def __init__(self) -> None:
        self.signals: list[Signal] = []
        self._held: dict[InstrumentId, tuple[int, StrategyId]] = {}
        self._types: dict[InstrumentId, OptionType] = {}  # of what is held
        self._entries = 0

    def on_intent(self, intent: OrderIntent) -> None:
        if intent.spec is not None:
            opt_type = intent.spec.opt_type
            if opt_type is None:
                raise RunError("an entry that is not an option")
            self._entries += 1  # the ids are the same in every run
            held = InstrumentId(f"SIM:{intent.spec.underlying}-{opt_type.value}-{self._entries}")
            self._types[held] = opt_type
            action = "entry"
        else:
            assert intent.instrument_id is not None  # OrderIntent has one or the other
            held, action = intent.instrument_id, "exit"
            opt_type = self._types[held]
        self.signals.append(Signal(intent.ts, action, intent.side.value, opt_type.value))
        change = intent.lots if intent.side is Side.BUY else -intent.lots
        quantity = self._held.get(held, (0, intent.strategy_id))[0] + change
        if quantity:
            self._held[held] = (quantity, intent.strategy_id)
        else:
            del self._held[held]
            del self._types[held]

    def option_type(self, instrument_id: InstrumentId) -> OptionType | None:
        return self._types.get(instrument_id)

    def position(
        self, instrument_id: InstrumentId, strategy_id: StrategyId | None = None
    ) -> Position | None:
        for each in self.positions(strategy_id):
            if each.instrument_id == instrument_id:
                return each
        return None

    def positions(self, strategy_id: StrategyId | None = None) -> Sequence[Position]:
        return tuple(
            Position(instrument, BrokerName("standin"), owner, quantity, avg_price=Decimal(0))
            for instrument, (quantity, owner) in self._held.items()
            if strategy_id in (None, owner)
        )

    def day_pnl(self, strategy_id: StrategyId | None = None) -> Decimal:
        return Decimal(0)


# --- The separate calculation -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Rules:
    period: int
    multiplier: Decimal
    minutes: int  # of a bar
    trade_both_sides: bool
    cutoff: time
    leaving: time
    bars_after_gap: int

    @staticmethod
    def of(params: Mapping[str, Any]) -> Rules:
        """From parameters the strategy has accepted."""
        timeframe = str(params["timeframe"])
        return Rules(
            period=params["period"],
            multiplier=Decimal(str(params["multiplier"])),
            minutes=int(timeframe[:-1]) * (60 if timeframe.endswith("h") else 1),
            trade_both_sides=params["trade_both_sides"],
            cutoff=time.fromisoformat(params["entry_cutoff"]),
            leaving=time.fromisoformat(params["exit_time"]),
            bars_after_gap=params["bars_after_gap"],
        )


@dataclass(frozen=True, slots=True)
class Candle:
    session: TradingSession
    start: datetime
    end: datetime
    high: Decimal
    low: Decimal
    close: Decimal


def candles(session: TradingSession, bars: Sequence[StoredBar], minutes: int) -> list[Candle]:
    """The bars of one day, counted from the open of each window. A bar with a minute missing is
    still a bar; one with every minute missing is a hole.
    """
    length = timedelta(minutes=minutes)
    out: list[Candle] = []
    for bar in (stored.bar for stored in bars):
        prices = (bar.open, bar.high, bar.low, bar.close)
        if not all(p.is_finite() and p > 0 for p in prices):
            continue
        window = session.window_at(bar.start_ts)
        if window is None:
            continue
        opens, closes = window
        if (bar.start_ts - opens) % _MINUTE or bar.end_ts != min(bar.start_ts + _MINUTE, closes):
            continue
        start = opens + (bar.start_ts - opens) // length * length
        if out and out[-1].start == start:
            held = out[-1]
            high, low = max(held.high, bar.high), min(held.low, bar.low)
            out[-1] = Candle(session, start, held.end, high, low, bar.close)
        else:
            end = min(start + length, closes)
            out.append(Candle(session, start, end, bar.high, bar.low, bar.close))
    return out


def _hole(calendar: Calendar, before: Candle, after: Candle) -> bool:
    """Whether a bar is missing between the two. A night, a holiday or a pause is not one."""
    if before.end == after.start:
        return False
    first, second = before.session, after.session
    if first == second:
        windows = first.windows
        return not any(
            before.end == a[1] and after.start == b[0]
            for a, b in zip(windows, windows[1:], strict=False)
        )
    day = before.end.astimezone(EXCHANGE_TZ).date() + _DAY
    while day < after.start.astimezone(EXCHANGE_TZ).date():
        session = calendar.session(EXCHANGE, day)
        if session is not None and session.kind is SessionKind.REGULAR:
            return True  # a whole trading day with nothing stored
        day += _DAY
    return before.end != first.close or after.start != second.open


@dataclass(slots=True)
class _Supertrend:
    """Wilder's average true range, and bands at hl2 +- m * ATR that only tighten."""

    period: int
    multiplier: Decimal
    count: int = 0
    total: Decimal = Decimal(0)
    atr: Decimal | None = None
    close: Decimal | None = None
    upper: Decimal = Decimal(0)
    lower: Decimal = Decimal(0)
    trend: int = 0  # 0 before there is an ATR

    def take(self, bar: Candle) -> bool:
        """Whether the trend flipped on this bar."""
        previous = self.close
        span = bar.high - bar.low
        if previous is not None:
            span = max(span, abs(bar.high - previous), abs(bar.low - previous))
        self.close = bar.close
        if self.atr is None:
            self.count += 1
            self.total += span
            if self.count < self.period:
                return False
            self.atr = self.total / self.period
        else:
            self.atr = (self.atr * (self.period - 1) + span) / self.period
        middle = (bar.high + bar.low) / 2
        upper = middle + self.multiplier * self.atr
        lower = middle - self.multiplier * self.atr
        if not self.trend:
            self.upper, self.lower = upper, lower
            self.trend = 1 if bar.close > middle else -1
            return False
        assert previous is not None
        if upper < self.upper or previous > self.upper:
            self.upper = upper
        if lower > self.lower or previous < self.lower:
            self.lower = lower
        if (self.trend < 0 and bar.close > self.upper) or (
            self.trend > 0 and bar.close < self.lower
        ):
            self.trend = -self.trend
            return True
        return False


def separate_calculation(
    calendar: Calendar, warm: Sequence[Candle], run: Sequence[Candle], rules: Rules, ready: int
) -> tuple[tuple[Signal, ...], tuple[tuple[datetime, int], ...]]:
    """The signals and flips of the bars of `run`, after `warm`. `ready` is the number of bars
    after which the series may be acted on.
    """
    supertrend = _Supertrend(rules.period, rules.multiplier)
    held: set[str] = set()
    signals: list[Signal] = []
    flips: list[tuple[datetime, int]] = []
    previous: Candle | None = None
    since = 0
    with localcontext() as context:
        context.prec = 28
        for number, bar in enumerate((*warm, *run), start=1):
            broken = previous is None or _hole(calendar, previous, bar)
            since = 0 if broken else since + 1
            previous = bar
            flipped = supertrend.take(bar)
            if number <= len(warm):
                continue
            if flipped:
                flips.append((bar.end, supertrend.trend))
            if number < ready:
                continue
            end = bar.end.astimezone(EXCHANGE_TZ).time()
            if end >= rules.leaving:
                signals.extend(Signal(bar.end, "exit", "SELL", side) for side in sorted(held))
                held.clear()
                continue
            if not supertrend.trend:
                continue
            wanted, opposite = ("CE", "PE") if supertrend.trend > 0 else ("PE", "CE")
            if opposite in held:
                signals.append(Signal(bar.end, "exit", "SELL", opposite))
                held.remove(opposite)
            if (
                flipped
                and (wanted == "CE" or rules.trade_both_sides)
                and wanted not in held
                and end <= rules.cutoff
                and since >= rules.bars_after_gap
            ):
                signals.append(Signal(bar.end, "entry", "BUY", wanted))
                held.add(wanted)
    return tuple(signals), tuple(flips)


# --- The run ------------------------------------------------------------------------------------


def _session(calendar: Calendar, day: date) -> TradingSession | None:
    """The regular session of a day, or None."""
    try:
        session = calendar.session(EXCHANGE, day)
    except CalendarError:  # the calendar does not cover the day
        return None
    if session is None or session.kind is not SessionKind.REGULAR:
        return None
    return session


def _minute_bars(store: MarketDataStore, day: date, instrument: InstrumentId) -> list[StoredBar]:
    return list(store.read_bars(BarDataset.BROKER_HISTORY, day, {instrument}, Timeframe("1m")))


def _params(config: RunConfig) -> Mapping[str, Any]:
    if len(config.strategies) != 1 or config.strategies[0].type != STRATEGY_TYPE:
        raise RunError(f"the config needs one strategy of type '{STRATEGY_TYPE}'")
    params = config.strategies[0].params
    if not isinstance(params.get("instrument"), str):
        raise RunError("the strategy has no instrument")
    return params


def _backtest(config: RunConfig) -> RunConfig:
    """A backtest with the file's data and strategy settings, whatever else the file says."""
    return RunConfig(
        mode=Mode.BACKTEST,
        feed=FeedConfig(name="replay"),
        broker=BrokerConfig(name="simulated"),
        storage=config.storage,
        calendar_dir=str(REPOSITORY / config.calendar_dir),
        hub=config.hub,
        features=config.features,
        strategies=config.strategies,
    )


def run(
    config: RunConfig,
    *,
    start: date | None = None,
    end: date | None = None,
    types: Mapping[str, Any] | None = None,
) -> Report:
    """Replay the days from `start` to `end` and calculate the same days separately. `types` are
    the strategy types, for a test with a wrong one.
    """
    params = _params(config)
    instrument = InstrumentId(params["instrument"])
    config = _backtest(config)
    store = ParquetMarketDataStore(REPOSITORY / config.storage.market_data)
    calendar = load_calendar(Path(config.calendar_dir))
    stored: Sequence[date] = store.trade_dates(BarDataset.BROKER_HISTORY)

    days: list[date] = []
    replayed: list[tuple[TradingSession, list[StoredBar]]] = []
    left_out = 0
    for day in stored:
        if (start is not None and day < start) or (end is not None and day > end):
            continue
        minutes = _minute_bars(store, day, instrument)
        if not minutes:
            continue
        session = _session(calendar, day)
        if session is None:
            left_out += 1
            continue
        days.append(day)
        replayed.append((session, minutes))
    if not days:
        raise RunError("there are no stored 1m bars of the instrument on a regular session")

    book = StandInBook()
    engine = build_engine(
        config,
        source=stored_bars(store, BarDataset.BROKER_HISTORY, days),
        instruments=(instrument,),
        history=store,
        strategy_types=types,
        portfolio=book,
        option_type_of=book.option_type,
    )
    rules = Rules.of(params)  # after the engine has checked the parameters

    # The engine warms up on the last `needed` bars before the first day, or all there are.
    needed = max(config.features.warmup_bars, 5 * rules.period)
    warm: list[Candle] = []
    for day in reversed([d for d in stored if d < days[0]]):
        if len(warm) >= needed:
            break
        session = _session(calendar, day)
        if session is not None:
            warm[:0] = candles(session, _minute_bars(store, day, instrument), rules.minutes)
    warm = warm[-needed:]
    bars = [c for session, minutes in replayed for c in candles(session, minutes, rules.minutes)]
    expected, flips = separate_calculation(calendar, warm, bars, rules, needed)

    configure_logging(run_id=engine.run_id, mode=Mode.BACKTEST, clock=engine.clock)
    engine.bus.subscribe(OrderIntent, book.on_intent, critical=True)
    engine.start()
    return Report(
        days=tuple(days),
        left_out=left_out,
        bars=len(bars),
        warm_bars=len(warm),
        ran=tuple(book.signals),
        expected=expected,
        flips=flips,
        failed=engine.status is not RunStatus.FINISHED,
    )


def _when(ts: datetime) -> str:
    return ts.astimezone(EXCHANGE_TZ).strftime("%Y-%m-%d %H:%M")


def _counted(signals: Sequence[Signal]) -> str:
    entries = sum(each.action == "entry" for each in signals)
    return f"{entries} entries, {len(signals) - entries} exits"


def _by_time(signals: Sequence[Signal]) -> dict[datetime, list[Signal]]:
    out: dict[datetime, list[Signal]] = {}
    for each in signals:
        out.setdefault(each.ts, []).append(each)
    return out


def _named(signals: Sequence[Signal]) -> str:
    return ", ".join(f"{s.action} {s.side} {s.option_type}" for s in signals)


def _differences(report: Report) -> list[str]:
    """One line per signal that is in one list only, and one per time with the same signals in
    another order, oldest first.
    """
    ran, expected = _by_time(report.ran), _by_time(report.expected)
    out: list[str] = []
    for ts in sorted(ran.keys() | expected.keys()):
        here, there = ran.get(ts, []), expected.get(ts, [])
        extra, missing = Counter(here) - Counter(there), Counter(there) - Counter(here)
        out += [f"  only in the run: {_when(ts)} {_named([s])}" for s in extra.elements()]
        out += [
            f"  only in the separate calculation: {_when(ts)} {_named([s])}"
            for s in missing.elements()
        ]
        if not extra and not missing and here != there:
            out.append(
                f"  order differs at {_when(ts)}: run {_named(here)}; "
                f"separate calculation {_named(there)}"
            )
    return out


def _flip_lines(report: Report, days: Iterable[date]) -> list[str]:
    out = []
    for day in days:
        if day not in report.days:
            out.append(f"flips on {day.isoformat()}: that day is not in the run")
            continue
        found = ", ".join(
            f"{ts.astimezone(EXCHANGE_TZ):%H:%M} {'up' if trend > 0 else 'down'}"
            for ts, trend in report.flips
            if ts.astimezone(EXCHANGE_TZ).date() == day
        )
        out.append(f"flips on {day.isoformat()}: {found or 'no flip'}")
    return out


def _write(signals: Sequence[Signal]) -> None:
    path = REPOSITORY / OUTPUT
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["time,action,side,option_type"]
    lines += [
        f"{s.ts.astimezone(EXCHANGE_TZ).isoformat()},{s.action},{s.side},{s.option_type}"
        for s in signals
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main(argv: Sequence[str] | None = None, *, types: Mapping[str, Any] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m trading.tools.run_signals")
    parser.add_argument("--config", type=Path, required=True, help="with the strategy")
    parser.add_argument("--from", dest="start", type=date.fromisoformat, help="first day")
    parser.add_argument("--to", dest="end", type=date.fromisoformat, help="last day")
    parser.add_argument(
        "--flips", nargs="+", default=[], type=date.fromisoformat,
        help="days whose flip times are printed",
    )
    args = parser.parse_args(argv)
    try:
        report = run(load_config(args.config), start=args.start, end=args.end, types=types)
    except (ConfigError, CalendarError, StorageError, ProfileError, ReplayError, RunError) as error:
        print(f"error: {error}")
        return 1

    print(
        f"{len(report.days)} days replayed, {report.days[0]} to {report.days[-1]}; "
        f"{report.bars} bars, "
        f"after {report.warm_bars} bars of warm-up; {report.left_out} stored days left out"
    )
    if report.failed:
        print("error: the run did not finish; see the log. Its lists are not complete.")
        return 1
    _write(report.ran)
    differences = _differences(report)
    print(f"run: {_counted(report.ran)}; separate calculation: {_counted(report.expected)}")
    print(f"differences: {len(differences)}")
    for line in differences:
        print(line)
    for line in _flip_lines(report, args.flips):
        print(line)
    print(f"signals written to {OUTPUT.as_posix()}")
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
