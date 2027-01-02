"""The signal-only run and its separate calculation (card P4-3). Every bar here is made up."""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_engine import clean_logging  # noqa: F401  (a fixture)
from tests.test_parquet import record
from trading.core.clock import EXCHANGE_TZ
from trading.core.config import RunConfig, load_config
from trading.core.events import BarEvent, FeatureValue, OrderIntent
from trading.core.interfaces import Context
from trading.core.models import StoredBar
from trading.core.types import (
    AtmOffset,
    BarDataset,
    BrokerName,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    Mode,
    OptionType,
    Side,
    StrategyId,
    Timeframe,
    cash_id,
)
from trading.storage.parquet import ParquetMarketDataStore
from trading.strategies.supertrend.strategy import SupertrendLong
from trading.tools import run_signals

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
MON, TUE, MUHURAT, THU, FRI = (date(2031, 1, d) for d in (6, 7, 8, 9, 10))
SOURCE = BrokerName("alpha")
INDEX = cash_id("NSE", "MADEUP")

PARAMS: dict[str, Any] = {
    "instrument": str(INDEX),
    "underlying": "MADEUP",
    "timeframe": "5m",
    "period": 3,
    "multiplier": 2,
    "lots": 1,
    "expiry_rule": "weekly_nearest",
    "strike_rule": "ATM",
    "trade_both_sides": True,
    "entry_cutoff": "14:45",
    "exit_time": "15:15",
    "bars_after_gap": 2,
}


def price(day: date, minute: int) -> Decimal:
    """A made-up zigzag in the 1000s, so that the trend flips often."""
    leg = 35 + day.day % 5 * 4
    step = (minute + day.day * 7) % (2 * leg)
    height = step if step < leg else 2 * leg - step
    return Decimal(1000 + day.day * 3 + height * 2 + (minute * 37) % 11)


def minutes(
    day: date, skip: range = range(0), count: int = 375, opens: tuple[int, int] = (9, 15)
) -> list[StoredBar]:
    first = datetime(day.year, day.month, day.day, *opens, tzinfo=EXCHANGE_TZ)
    out = []
    for n in range(count):
        if n in skip:
            continue
        close = price(day, n)
        begin = first + timedelta(minutes=n)
        end = begin + timedelta(minutes=1)
        bar = BarEvent(
            ts=end, instrument_id=INDEX, timeframe=Timeframe("1m"), open=close,
            high=close + 3, low=close - 2, close=close, volume=0, start_ts=begin, end_ts=end,
            source=SOURCE,
        )
        out.append(StoredBar(bar, frozenset({SOURCE})))
    return out


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "config" / "calendars"
    folder.mkdir(parents=True)
    (folder / "sessions-NSE.yaml").write_text(SESSIONS, encoding="utf-8")
    store = ParquetMarketDataStore(tmp_path / "data" / "market")
    made_up = replace(record("SPOT", kind=InstrumentKind.IDX), instrument_id=INDEX)
    instruments = {INDEX: made_up}
    for bars in (
        minutes(MON),
        minutes(TUE, skip=range(100, 123)),  # a hole in the middle of the day
        minutes(MUHURAT, count=60, opens=(18, 0)),
        minutes(THU, skip=range(372, 375)),  # the last minutes are missing
        minutes(FRI, skip=range(200, 202)),  # two minutes of a 5m bar: no hole
    ):
        day = bars[0].bar.end_ts.date()
        store.write_bars(BarDataset.BROKER_HISTORY, day, bars, instruments)
    monkeypatch.setattr(run_signals, "REPOSITORY", tmp_path)
    write_config(tmp_path)
    return tmp_path


def write_config(root: Path, mode: str = "backtest", **params: Any) -> Path:
    data = {
        "mode": mode,
        "feed": {"name": "replay"},
        "broker": {"name": "simulated"},
        "features": {"warmup_bars": 40},
        "strategies": [{"id": "st", "type": "supertrend", "params": PARAMS | params}],
    }
    path = root / "run.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def run(root: Path, **arguments: Any) -> run_signals.Report:
    return run_signals.run(load_config(root / "run.yaml"), **arguments)


def main(root: Path, *arguments: str, types: Mapping[str, Any] | None = None) -> int:
    return run_signals.main(["--config", str(root / "run.yaml"), *arguments], types=types)


def counts(signals: Sequence[run_signals.Signal]) -> tuple[int, int]:
    entries = sum(s.action == "entry" for s in signals)
    return entries, len(signals) - entries


# --- The two lists ------------------------------------------------------------------------------


@pytest.mark.parametrize("start", [None, TUE, THU])
def test_the_lists_are_equal(root: Path, start: date | None) -> None:
    found = run(root, start=start)
    assert found.ran == found.expected
    assert min(counts(found.ran)) > 3 and not found.failed
    assert {s.option_type for s in found.ran} == {"CE", "PE"}


def test_warm_up_comes_from_the_days_before(root: Path) -> None:
    whole, later = run(root), run(root, start=TUE)
    assert (whole.days, whole.left_out, whole.warm_bars) == ((MON, TUE, THU, FRI), 1, 0)
    assert (later.days, later.warm_bars) == ((TUE, THU, FRI), 40)
    # The first day of the whole store warms the series up, so it gives its first signal later.
    first_of_day = datetime(2031, 1, 6, 9, 15, tzinfo=EXCHANGE_TZ) + timedelta(minutes=5 * 40)
    assert whole.ran[0].ts >= first_of_day


def test_the_last_day(root: Path) -> None:
    found = run(root, start=TUE, end=TUE)
    assert found.days == (TUE,)
    assert found.ran == found.expected
    assert {s.ts.date() for s in found.ran} == {TUE}


@pytest.mark.parametrize(
    "changes",
    [
        {"trade_both_sides": False},
        {"entry_cutoff": "11:00"},
        {"exit_time": "13:00", "entry_cutoff": "12:00"},
        {"bars_after_gap": 30},
        {"period": 5, "multiplier": 3},
        {"timeframe": "3m"},
    ],
)
def test_the_rules_follow_the_parameters(root: Path, changes: dict[str, Any]) -> None:
    usual = run(root, start=TUE)
    write_config(root, **changes)
    found = run(root, start=TUE)
    assert found.ran == found.expected
    assert found.ran and found.ran != usual.ran


def test_a_wrong_strategy_is_reported_with_the_time(
    root: Path, capsys: pytest.CaptureFixture[str], clean_logging: None  # noqa: F811
) -> None:
    class Forgetful(SupertrendLong):
        dropped = False

        def on_bar(
            self,
            bar: BarEvent,
            features: Mapping[str, Mapping[str, FeatureValue]],
            ctx: Context,
        ) -> Sequence[OrderIntent]:
            intents = super().on_bar(bar, features, ctx)
            if intents and not self.dropped:
                self.dropped = True
                return intents[1:]
            return intents

    right = run(root, start=TUE).ran[0]
    assert main(root, "--from", TUE.isoformat()) == 0
    capsys.readouterr()
    wrong = main(root, "--from", TUE.isoformat(), types={"supertrend": Forgetful})
    printed = capsys.readouterr().out
    assert wrong == 1
    assert (
        f"only in the separate calculation: {right.ts:%Y-%m-%d %H:%M} entry BUY "
        f"{right.option_type}"
    ) in printed


def same_time(signals: Sequence[run_signals.Signal]) -> list[list[tuple[str, str]]]:
    """The (action, option type) of each time that has more than one signal, in list order."""
    at: dict[datetime, list[tuple[str, str]]] = {}
    for each in signals:
        at.setdefault(each.ts, []).append((each.action, each.option_type))
    return [found for found in at.values() if len(found) > 1]


def test_a_flip_exits_before_it_enters_on_both_lists(root: Path) -> None:
    found = run(root, start=TUE)
    for signals in (found.ran, found.expected):
        flips = same_time(signals)
        assert flips
        for (first, held), (second, wanted) in flips:
            assert (first, second) == ("exit", "entry") and held != wanted


def test_signals_of_one_time_in_the_wrong_order_are_reported(
    root: Path, capsys: pytest.CaptureFixture[str], clean_logging: None  # noqa: F811
) -> None:
    class Backwards(SupertrendLong):
        def on_bar(
            self,
            bar: BarEvent,
            features: Mapping[str, Mapping[str, FeatureValue]],
            ctx: Context,
        ) -> Sequence[OrderIntent]:
            return tuple(reversed(super().on_bar(bar, features, ctx)))

    right = run(root, start=TUE)
    assert main(root, "--from", TUE.isoformat(), types={"supertrend": Backwards}) == 1
    printed = capsys.readouterr().out
    flips = [
        ts for ts in sorted({s.ts for s in right.ran})
        if sum(s.ts == ts for s in right.ran) > 1
    ]
    assert f"differences: {len(flips)}" in printed
    assert f"order differs at {flips[0]:%Y-%m-%d %H:%M}: run entry BUY " in printed
    assert "only in" not in printed


def test_a_disabled_strategy_fails_the_run(
    root: Path, capsys: pytest.CaptureFixture[str], clean_logging: None  # noqa: F811
) -> None:
    class Broken(SupertrendLong):
        def on_bar(
            self,
            bar: BarEvent,
            features: Mapping[str, Mapping[str, FeatureValue]],
            ctx: Context,
        ) -> Sequence[OrderIntent]:
            raise ValueError(str(bar.close))

    assert main(root, types={"supertrend": Broken}) == 1
    out, err = capsys.readouterr()
    assert "error: the run did not finish" in out
    assert not _PRICE.search(out + err)


# --- Output -------------------------------------------------------------------------------------

_PRICE = re.compile(r"(?<![\d:.T-])1[0-9]{3}(\.\d+)?(?![\d:-])")  # the made-up prices


def test_two_runs_are_identical(
    root: Path, capsys: pytest.CaptureFixture[str], clean_logging: None  # noqa: F811
) -> None:
    written = root / "data" / "signals" / "signals.csv"
    assert main(root, "--from", TUE.isoformat()) == 0
    first, said = written.read_bytes(), capsys.readouterr().out
    assert main(root, "--from", TUE.isoformat()) == 0
    assert (written.read_bytes(), capsys.readouterr().out) == (first, said)
    assert "differences: 0" in said and "data/signals/signals.csv" in said


def test_the_written_list(
    root: Path, capsys: pytest.CaptureFixture[str], clean_logging: None  # noqa: F811
) -> None:
    assert main(root) == 0
    lines = (root / "data" / "signals" / "signals.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "time,action,side,option_type"
    assert len(lines) == 1 + len(run(root).ran)
    assert re.fullmatch(r"2031-01-\d\dT\d\d:\d\d:00\+05:30,entry,BUY,(CE|PE)", lines[1])


def test_nothing_printed_or_logged_holds_a_price(
    root: Path, capsys: pytest.CaptureFixture[str], clean_logging: None  # noqa: F811
) -> None:
    assert _PRICE.search("close 1042.5")  # the pattern does find one
    assert main(root, "--from", TUE.isoformat(), "--flips", TUE.isoformat()) == 0
    out, err = capsys.readouterr()
    written = (root / "data" / "signals" / "signals.csv").read_text(encoding="utf-8")
    assert not _PRICE.search(out + err + written)


def test_flip_times_of_the_days_asked_for(
    root: Path, capsys: pytest.CaptureFixture[str], clean_logging: None  # noqa: F811
) -> None:
    arguments = ("--from", TUE.isoformat(), "--flips", TUE.isoformat(), MUHURAT.isoformat())
    assert main(root, *arguments) == 0
    printed = capsys.readouterr().out
    line = next(x for x in printed.splitlines() if x.startswith(f"flips on {TUE}"))
    assert re.fullmatch(rf"flips on {TUE}: (\d\d:\d\d (up|down))(, \d\d:\d\d (up|down))+", line)
    assert f"flips on {MUHURAT}: that day is not in the run" in printed


# --- Refusals -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("prepare", "message"),
    [
        (lambda root: write_config(root, instrument="NSE:OTHER"), "no stored 1m bars"),
        (lambda root: write_config(root, period=0), "period"),
        (
            lambda root: (root / "run.yaml").write_text(
                "mode: backtest\nfeed: {name: replay}\n", encoding="utf-8"
            ),
            "one strategy of type 'supertrend'",
        ),
    ],
)
def test_refusals(
    root: Path,
    prepare: Any,
    message: str,
    capsys: pytest.CaptureFixture[str],
    clean_logging: None,  # noqa: F811
) -> None:
    prepare(root)
    assert main(root) == 1
    assert message in capsys.readouterr().out
    assert not (root / "data" / "signals").exists()


@pytest.mark.parametrize("mode", ["paper", "live"])
def test_the_run_is_a_backtest_whatever_the_file_says(
    root: Path, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(root, mode=mode)
    built: list[RunConfig] = []
    real = run_signals.build_engine

    def spy(config: RunConfig, **arguments: Any) -> Any:
        built.append(config)
        return real(config, **arguments)

    monkeypatch.setattr(run_signals, "build_engine", spy)
    found = run(root, start=TUE)
    assert found.ran == found.expected and not found.failed
    (config,) = built
    assert (config.mode, config.feed.name) == (Mode.BACKTEST, "replay")
    assert config.feed.data_credentials is None
    assert config.broker is not None and config.broker.name == "simulated"
    assert config.broker.trading_credentials is None


def test_the_separate_calculation_imports_no_library_or_strategy_code() -> None:
    tree = ast.parse(Path(run_signals.__file__).read_text(encoding="utf-8"))
    imported = [
        name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for name in (
            [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else [f"{node.module}.{a.name}" for a in node.names]
        )
    ]
    assert imported
    assert not [n for n in imported if n.startswith(("trading.features", "trading.strategies"))]


# --- The stand-in book --------------------------------------------------------------------------


def intent(
    side: Side, *, spec: InstrumentSpec | None = None, held: InstrumentId | None = None
) -> OrderIntent:
    ts = datetime(2031, 1, 6, 10, 0, tzinfo=EXCHANGE_TZ)
    return OrderIntent(
        ts=ts, intent_id=f"{side}{spec}{held}", strategy_id=StrategyId("st"), side=side, lots=2,
        spec=spec, instrument_id=held,
    )


def put() -> InstrumentSpec:
    return InstrumentSpec(
        underlying="MADEUP", kind=InstrumentKind.OPT, opt_type=OptionType.PE,
        expiry_rule="weekly_nearest", strike_rule=AtmOffset(0),
    )


@pytest.mark.parametrize(("opening", "closing", "signed"), [
    (Side.BUY, Side.SELL, 2),
    (Side.SELL, Side.BUY, -2),  # a short is not ruled out (decision 106)
])
def test_the_book_fills_every_intent_at_once(opening: Side, closing: Side, signed: int) -> None:
    book, again = run_signals.StandInBook(), run_signals.StandInBook()
    for each in (book, again):
        each.on_intent(intent(opening, spec=put()))
    (held,) = book.positions()
    assert held.quantity == signed
    assert held.instrument_id == again.positions()[0].instrument_id
    assert book.position(held.instrument_id) == held
    assert book.option_type(held.instrument_id) is OptionType.PE
    assert book.positions(StrategyId("other")) == ()

    book.on_intent(intent(closing, held=held.instrument_id))
    assert book.positions() == ()
    assert [s.action for s in book.signals] == ["entry", "exit"]
    assert [s.option_type for s in book.signals] == ["PE", "PE"]
