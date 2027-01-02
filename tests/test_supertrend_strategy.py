"""The Supertrend long-options strategy (task card P4-2). All bars and positions are made up."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_engine import (
    FRI,
    MON,
    MUHURAT_DAY,
    SESSIONS,
    WED,
    config,
    minute_ticks,
    moment,
    recorded,
    stored_day,
)
from tests.test_parquet import record
from trading.app.engine import RunStatus, build_engine
from trading.app.fakes import EmptyPortfolio
from trading.core.clock import EXCHANGE_TZ
from trading.core.config import StrategyConfig
from trading.core.events import BarEvent, FeatureValue, OrderIntent
from trading.core.models import Position
from trading.core.types import (
    AtmOffset,
    BarDataset,
    BrokerName,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    Need,
    OptionType,
    Side,
    StrategyId,
    Timeframe,
    feature_key,
)
from trading.storage.parquet import ParquetMarketDataStore
from trading.strategies.loader import StrategyError, discover, load

ROOT = Path(__file__).resolve().parent.parent
SPOT = InstrumentId("NSE:NIFTY50")
CE = InstrumentId("NFO:MADEUP:CE")
PE = InstrumentId("NFO:MADEUP:PE")
M5 = Timeframe("5m")
KEY = feature_key(SPOT, M5, "supertrend(10,3)")
UP, DOWN = 1, -1

PARAMS: dict[str, Any] = {
    "instrument": "NSE:NIFTY50",
    "underlying": "NIFTY",
    "timeframe": "5m",
    "period": 10,
    "multiplier": 3,
    "lots": 1,
    "expiry_rule": "weekly_nearest",
    "strike_rule": "ATM",
    "trade_both_sides": True,
    "entry_cutoff": "14:45",
    "exit_time": "15:15",
    "bars_after_gap": 2,
}


class Book(EmptyPortfolio):
    """Made-up positions of the one strategy."""

    def __init__(self, **held: int) -> None:
        self.held = {{"ce": CE, "pe": PE}[name]: units for name, units in held.items()}

    def positions(self, strategy_id: StrategyId | None = None) -> Sequence[Position]:
        return [
            Position(i, BrokerName("replay"), strategy_id, units, Decimal(1))
            for i, units in self.held.items()
        ]


class Ctx:
    """Only what this strategy reads."""

    def __init__(self, book: Book) -> None:
        self.portfolio = book
        self.log = logging.getLogger("made-up")

    def option_type(self, instrument_id: InstrumentId) -> OptionType | None:
        return {CE: OptionType.CE, PE: OptionType.PE}.get(instrument_id)


def made(**changes: Any) -> Any:
    params = {**PARAMS, **changes}
    config = StrategyConfig(id="st", type="supertrend", params=params)
    [strategy] = load((config,), discover())
    return strategy


def at(clock: str) -> datetime:
    hour, minute = (int(part) for part in clock.split(":"))
    return datetime(2031, 1, 6, hour, minute, tzinfo=EXCHANGE_TZ)


def step(
    strategy: Any,
    clock: str,
    trend: int | None,
    *,
    flipped: bool = False,
    since: int = 50,
    book: Book | None = None,
    price: int = 100,
) -> list[tuple[str, str]]:
    """One closed bar ending at `clock`; what was asked, as (side, held id or option type)."""
    return [what(i) for i in intents(strategy, clock, trend, flipped, since, book, price)]


def intents(
    strategy: Any,
    clock: str,
    trend: int | None,
    flipped: bool = False,
    since: int = 50,
    book: Book | None = None,
    price: int = 100,
) -> Sequence[OrderIntent]:
    end = at(clock)
    value = Decimal(price)
    bar = BarEvent(
        ts=end, instrument_id=SPOT, timeframe=M5, open=value, high=value, low=value,
        close=value, volume=0, start_ts=end - timedelta(minutes=5), end_ts=end,
    )
    features: dict[str, dict[str, FeatureValue]] = {
        KEY: {"value": value, "trend": trend, "flipped": flipped, "bars_since_gap": since}
    }
    return strategy.on_bar(bar, features, Ctx(book or Book()))  # type: ignore[no-any-return]


def what(intent: OrderIntent) -> tuple[str, str]:
    if intent.spec is not None:
        assert intent.instrument_id is None and intent.spec.opt_type is not None
        return intent.side.value, intent.spec.opt_type.value
    return intent.side.value, str(intent.instrument_id)


def test_it_is_found_and_asks_for_the_signal_series() -> None:
    assert made().needs == (Need(SPOT, M5, ("supertrend(10,3)",)),)
    assert made(multiplier="2.5", period=7).needs[0].features == ("supertrend(7,2.5)",)


# --- Signals ----------------------------------------------------------------------------

# (bar end, trend, flipped, held, expected): a made-up day, written out by hand.
Row = tuple[str, int, bool, dict[str, int], list[tuple[str, str]]]
BOTH_SIDES: list[Row] = [
    ("09:20", UP, False, {}, []),  # a trend with no flip is not chased
    ("10:00", DOWN, True, {}, [("BUY", "PE")]),
    ("10:05", DOWN, False, {"pe": 75}, []),
    ("11:00", UP, True, {"pe": 75}, [("SELL", PE), ("BUY", "CE")]),
    ("11:05", UP, False, {"ce": 75}, []),
    ("12:00", DOWN, True, {"ce": 75}, [("SELL", CE), ("BUY", "PE")]),
    ("12:05", DOWN, True, {"pe": 75}, []),  # that side is already held
]
CALLS_ONLY: list[Row] = [
    ("10:00", DOWN, True, {}, []),
    ("11:00", UP, True, {}, [("BUY", "CE")]),
    ("12:00", DOWN, True, {"ce": 75}, [("SELL", CE)]),
]


@pytest.mark.parametrize(
    ("both", "rows"), [(True, BOTH_SIDES), (False, CALLS_ONLY)], ids=["both sides", "calls only"]
)
def test_each_flip_gives_the_hand_written_intents(both: bool, rows: list[Row]) -> None:
    strategy = made(trade_both_sides=both)
    for clock, trend, flipped, held, expected in rows:
        asked = step(strategy, clock, trend, flipped=flipped, book=Book(**held))
        assert asked == expected, clock


def test_an_entry_is_a_spec_and_an_exit_is_the_held_contract() -> None:
    strategy = made(lots=2)
    out, into = intents(strategy, "11:00", UP, True, book=Book(pe=150))
    assert (out.side, out.instrument_id, out.spec, out.lots) == (Side.SELL, PE, None, 2)
    assert into.spec == InstrumentSpec(
        underlying="NIFTY", kind=InstrumentKind.OPT, opt_type=OptionType.CE,
        expiry_rule="weekly_nearest", strike_rule=AtmOffset(0),
    )
    assert (into.side, into.instrument_id, into.lots) == (Side.BUY, None, 2)
    assert out.ts == into.ts == at("11:00")


def test_the_cutoff_lets_a_bar_ending_at_it_enter_and_no_later_one() -> None:
    assert step(made(), "14:45", UP, flipped=True) == [("BUY", "CE")]
    assert step(made(), "14:50", UP, flipped=True) == []
    assert step(made(), "14:50", UP, flipped=True, book=Book(pe=75)) == [("SELL", PE)]


def test_from_the_exit_time_everything_is_exited_and_nothing_entered() -> None:
    strategy = made(entry_cutoff="15:10")
    assert step(strategy, "15:10", UP, book=Book(ce=75)) == []
    assert step(strategy, "15:15", UP, flipped=True, book=Book(ce=75)) == [("SELL", CE)]
    assert step(strategy, "15:20", DOWN, flipped=True, book=Book(ce=75, pe=75)) == [
        ("SELL", CE), ("SELL", PE),
    ]
    assert step(strategy, "15:30", UP, flipped=True) == []


def test_a_wrong_side_is_exited_without_a_flip_on_the_bar() -> None:
    """A flip hidden by a hole is still acted on (decision 87)."""
    assert step(made(), "12:00", DOWN, since=0, book=Book(ce=75)) == [("SELL", CE)]
    assert step(made(), "12:00", UP, since=0, book=Book(pe=75)) == [("SELL", PE)]


def test_exits_name_the_held_instrument_however_far_spot_has_moved() -> None:
    assert step(made(), "12:00", DOWN, book=Book(ce=75), price=999_999) == [("SELL", CE)]


def test_no_entry_soon_after_a_hole_while_an_exit_is_still_sent() -> None:
    strategy = made()
    for since in (0, 1):
        assert step(strategy, "11:00", UP, flipped=True, since=since) == []
        assert step(strategy, "11:00", UP, flipped=True, since=since, book=Book(pe=75)) == [
            ("SELL", PE)
        ]
    assert step(strategy, "11:10", UP, flipped=True, since=2) == [("BUY", "CE")]


def test_a_flat_book_after_a_rejected_entry_sends_nothing_until_the_next_flip() -> None:
    strategy = made()
    assert step(strategy, "10:00", UP, flipped=True) == [("BUY", "CE")]
    assert step(strategy, "10:05", UP) == []
    assert step(strategy, "10:10", UP) == []
    assert step(strategy, "10:15", DOWN, flipped=True) == [("BUY", "PE")]


def test_only_what_is_held_long_is_exited() -> None:
    assert step(made(), "15:15", UP, book=Book(ce=0, pe=-75)) == []


def test_with_no_trend_yet_only_the_exit_time_acts() -> None:
    assert step(made(), "11:00", None, book=Book(ce=75)) == []
    assert step(made(), "15:15", None, book=Book(ce=75)) == [("SELL", CE)]


@pytest.mark.parametrize(("clock", "trend"), [("12:00", UP), ("12:00", None), ("15:15", UP)])
def test_a_holding_with_no_option_type_raises(clock: str, trend: int | None) -> None:
    class Unknown(Book):
        def positions(self, strategy_id: StrategyId | None = None) -> Sequence[Position]:
            odd = Position(SPOT, BrokerName("replay"), strategy_id, 75, Decimal(1))
            return [*super().positions(strategy_id), odd]

    with pytest.raises(StrategyError, match="st: a held instrument is not an option"):
        step(made(), clock, trend, book=Unknown(ce=75))


def test_in_the_engine_a_holding_with_no_option_type_disables_the_strategy(
    tmp_path: Path,
) -> None:
    (tmp_path / "sessions-NSE.yaml").write_text(SESSIONS, encoding="utf-8")
    index = replace(record("SPOT", kind=InstrumentKind.IDX), instrument_id=SPOT)
    store = ParquetMarketDataStore(tmp_path / "market")
    for day, count, opens in (
        (WED, 375, moment(WED, 9, 15)),
        (MUHURAT_DAY, 60, moment(MUHURAT_DAY, 18, 0)),
        (FRI, 375, moment(FRI, 9, 15)),
    ):
        bars = [
            replace(b, bar=replace(b.bar, instrument_id=SPOT))
            for b in stored_day(day, count, opens)
        ]
        store.write_bars(BarDataset.BROKER_HISTORY, day, bars, {SPOT: index})
    params = {**PARAMS, "underlying": "MADEUP", "period": 2}
    engine = build_engine(
        config(
            calendar_dir=str(tmp_path),
            features={"warmup_bars": 100},
            strategies=[{"id": "st", "type": "supertrend", "params": params}],
        ),
        ticks=[replace(t, instrument_id=SPOT) for t in minute_ticks(moment(MON, 9, 15), 16)],
        history=store,
        portfolio=Book(ce=75),
        option_type_of=lambda _: None,
    )
    engine.start()
    assert engine.status is RunStatus.FAILED and engine.runners[0].disabled
    assert not [e for e in recorded(engine, OrderIntent)]


# --- Parameters -------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(PARAMS))
def test_every_parameter_is_required(name: str) -> None:
    params = {k: v for k, v in PARAMS.items() if k != name}
    config = StrategyConfig(id="st", type="supertrend", params=params)
    with pytest.raises(StrategyError, match=f"{name}: missing"):
        load((config,), discover())


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"stop_loss_percent": 30}, "stop_loss_percent: extra_forbidden"),
        ({"instrument": "NIFTY50"}, "instrument: string_pattern_mismatch"),
        ({"instrument": "NFO:NIFTY:FUT:2031-01-30"}, "instrument: string_pattern_mismatch"),
        ({"underlying": ""}, "underlying: string_pattern_mismatch"),
        ({"timeframe": "1d"}, "timeframe: string_pattern_mismatch"),
        ({"period": 0}, "period: greater_than"),
        ({"multiplier": 0}, "multiplier: greater_than"),
        ({"lots": 0}, "lots: greater_than"),
        ({"lots": 1.5}, "lots: int_type"),
        ({"expiry_rule": "weekly"}, "expiry_rule: literal_error"),
        ({"strike_rule": "OTM"}, "strike_rule: literal_error"),
        ({"trade_both_sides": "yes"}, "trade_both_sides: bool_type"),
        ({"entry_cutoff": "2:45"}, "entry_cutoff: string_pattern_mismatch"),
        ({"exit_time": 915}, "exit_time: string_type"),  # YAML reads an unquoted 15:15 so
        ({"entry_cutoff": "15:15"}, "st: entry_cutoff must be before exit_time"),
        ({"exit_time": "15:12"}, "st: exit_time is not a bar end of the timeframe"),
        ({"exit_time": "15:35"}, "st: exit_time is not a bar end of the timeframe"),
        ({"bars_after_gap": -1}, "bars_after_gap: greater_than_equal"),
    ],
)
def test_a_wrong_parameter_refuses_the_start(changes: dict[str, Any], reason: str) -> None:
    with pytest.raises(StrategyError, match=reason):
        made(**changes)


@pytest.mark.parametrize(
    ("timeframe", "exit_time"), [("1h", "14:15"), ("1h", "15:30"), ("3m", "15:12")]
)
def test_the_bar_ends_are_counted_from_the_session_open(timeframe: str, exit_time: str) -> None:
    made(timeframe=timeframe, exit_time=exit_time, entry_cutoff="14:00")


def test_the_commented_example_in_the_config_is_accepted() -> None:
    lines = (ROOT / "config" / "example-backtest.yaml").read_text(encoding="utf-8").splitlines()
    start = lines.index("# strategies:")
    block = []
    for line in lines[start:]:
        if not line.startswith("#"):
            break
        block.append(line.removeprefix("# "))
    entries = yaml.safe_load("\n".join(block))["strategies"]
    [strategy] = load([StrategyConfig.model_validate(e) for e in entries], discover())
    assert strategy.needs == made(trade_both_sides=True).needs
