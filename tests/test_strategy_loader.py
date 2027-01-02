"""The strategy loader and the plug-in base (task card P4-1). All strategies here are made up."""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import Field

from trading.core.clock import EXCHANGE_TZ
from trading.core.config import StrategyConfig
from trading.core.events import BarEvent, FeatureValue, OrderIntent
from trading.core.interfaces import Context
from trading.core.types import (
    AbsoluteStrike,
    AtmOffset,
    DeltaTarget,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    Need,
    OptionType,
    PremiumTarget,
    Side,
    StrategyId,
    Timeframe,
)
from trading.strategies.base import (
    PluginStrategy,
    StrategyParams,
    entry_key,
    intent_id,
)
from trading.strategies.loader import StrategyError, discover, load

ID = InstrumentId("NSE:MADEUP")
END = datetime(2031, 1, 6, 9, 20, tzinfo=EXCHANGE_TZ)
SECRET = "FAKEq7Zk2mP9xVb4"


class Params(StrategyParams):
    period: int = Field(gt=0)
    lots: int = 1
    level: Decimal = Field(default=Decimal("1.5"), strict=False)
    timeframes: tuple[str, ...] = Field(default=("5m",), strict=False)
    features: bool = True


class Made(PluginStrategy[Params]):
    type_name = "made"
    params_model = Params

    def build_needs(self, params: Params) -> Sequence[Need]:
        labels = (f"sma({params.period})",) if params.features else ()
        return tuple(Need(ID, Timeframe(t), labels) for t in params.timeframes)

    def on_bar(
        self, bar: BarEvent, features: Mapping[str, Mapping[str, FeatureValue]], ctx: Context
    ) -> Sequence[OrderIntent]:
        return ()


TYPES = {"made": Made}


def entry(strategy_id: str = "s1", type_name: str = "made", **params: Any) -> StrategyConfig:
    return StrategyConfig(id=strategy_id, type=type_name, params={"period": 3, **params})


def bar(end: datetime = END) -> BarEvent:
    price = Decimal(100)
    return BarEvent(
        ts=end, instrument_id=ID, timeframe=Timeframe("5m"), open=price, high=price, low=price,
        close=price, volume=0, start_ts=end.replace(minute=end.minute - 5), end_ts=end,
    )


def test_a_strategy_is_built_with_the_needs_of_its_parameters() -> None:
    first, second = load((entry(period=5), entry("s2", level="2.5")), TYPES)
    assert isinstance(first, Made) and first.id == StrategyId("s1")
    assert first.needs == (Need(ID, Timeframe("5m"), ("sma(5)",)),)
    assert first.params.period == 5
    assert isinstance(second, Made) and second.params.level == Decimal("2.5")


def test_an_unknown_type_is_refused() -> None:
    with pytest.raises(StrategyError, match="s1.*unknown strategy type.*surprise"):
        load((entry(type_name="surprise"),), TYPES)


def test_a_repeated_id_is_refused() -> None:
    with pytest.raises(StrategyError, match="more than one strategy.*s1"):
        load((entry(), entry()), TYPES)


@pytest.mark.parametrize(
    ("params", "name"),
    [
        ({}, "period: missing"),
        ({"period": 3, "surprise": SECRET}, "surprise: extra_forbidden"),
        ({"period": SECRET}, "period: int_type"),
        ({"period": True}, "period: int_type"),
        ({"period": 0}, "period: greater_than"),
    ],
)
def test_a_wrong_parameter_is_refused_and_no_value_is_repeated(
    params: dict[str, Any], name: str
) -> None:
    config = StrategyConfig(id="s1", type="made", params=params)
    with pytest.raises(StrategyError, match=name) as refused:
        load((config,), TYPES)
    assert SECRET not in str(refused.value)
    assert refused.value.__suppress_context__


def test_a_strategy_that_needs_nothing_is_refused() -> None:
    with pytest.raises(StrategyError, match="needs no bars"):
        load((entry(timeframes=[]),), TYPES)


def test_a_need_with_no_features_is_refused() -> None:
    with pytest.raises(StrategyError, match="no features"):
        load((entry(features=False),), TYPES)


def test_intent_ids_come_from_the_signal_and_nothing_else() -> None:
    expected = "s1|2031-01-06T03:50:00+00:00|entry|BUY"
    assert intent_id(StrategyId("s1"), END, "entry", "BUY") == expected
    assert intent_id(StrategyId("s1"), END.astimezone(UTC), "entry", "BUY") == intent_id(
        StrategyId("s1"), END, "entry", "BUY"
    )


def test_the_helpers_build_intents_for_the_signal_bar() -> None:
    [strategy] = load((entry(),), TYPES)
    assert isinstance(strategy, Made)
    spec = InstrumentSpec(underlying="MADEUP", kind=InstrumentKind.IDX)
    bought = strategy.entry(bar(), Side.BUY, spec, 2)
    assert (bought.strategy_id, bought.side, bought.lots, bought.spec) == ("s1", Side.BUY, 2, spec)
    assert bought.ts == END
    assert bought.intent_id == intent_id(strategy.id, END, "entry", entry_key(Side.BUY, spec))
    one = strategy.exit(bar(), InstrumentId("NFO:MADEUP:A"), Side.SELL, 1)
    two = strategy.exit(bar(), InstrumentId("NFO:MADEUP:B"), Side.SELL, 1)
    assert one.instrument_id == "NFO:MADEUP:A" and one.spec is None
    assert one.intent_id == intent_id(strategy.id, END, "exit", "NFO:MADEUP:A")
    assert one.intent_id != two.intent_id
    assert strategy.entry(bar(), Side.SELL, spec, 1).intent_id != bought.intent_id


def option(**changes: Any) -> InstrumentSpec:
    given: dict[str, Any] = {
        "underlying": "MADEUP", "kind": InstrumentKind.OPT, "opt_type": OptionType.PE,
        "expiry_rule": "weekly_nearest", "strike_rule": AtmOffset(0), **changes,
    }
    return InstrumentSpec(**given)


def test_the_entry_key_is_the_side_and_the_whole_spec_in_a_fixed_order() -> None:
    assert entry_key(Side.BUY, option()) == "BUY,MADEUP,OPT,PE,weekly_nearest,atm:0"
    index = InstrumentSpec(underlying="MADEUP", kind=InstrumentKind.IDX)
    assert entry_key(Side.SELL, index) == "SELL,MADEUP,IDX,-,-,-"
    dated = option(expiry_rule=date(2031, 1, 9), strike_rule=AbsoluteStrike(Decimal("100.0")))
    assert entry_key(Side.BUY, dated) == "BUY,MADEUP,OPT,PE,2031-01-09,strike:100"


def test_specs_that_differ_in_any_part_have_different_entry_keys() -> None:
    specs = [
        option(),
        option(underlying="OTHER"),
        option(opt_type=OptionType.CE),
        option(expiry_rule="monthly"),
        option(strike_rule=AtmOffset(-1)),
        option(strike_rule=AbsoluteStrike(Decimal(100))),
        option(strike_rule=AbsoluteStrike(Decimal(200))),
        option(strike_rule=PremiumTarget(Decimal(100), Decimal(5))),
        option(strike_rule=PremiumTarget(Decimal(100), Decimal(6))),
        option(strike_rule=DeltaTarget(Decimal(100), Decimal(5))),
    ]
    keys = [entry_key(Side.BUY, spec) for spec in specs]
    assert len(set(keys)) == len(specs)


def test_equal_specs_written_differently_have_one_entry_key() -> None:
    one = option(strike_rule=PremiumTarget(Decimal("35"), Decimal("2.5")))
    two = option(strike_rule=PremiumTarget(Decimal("35.00"), Decimal("2.50")))
    assert entry_key(Side.SELL, one) == entry_key(Side.SELL, two)


PLUGIN = """
from trading.strategies.base import PluginStrategy, StrategyParams


class Found(PluginStrategy[StrategyParams]):
    type_name = "{name}"
    params_model = StrategyParams

    def build_needs(self, params):
        return ()

    def on_bar(self, bar, features, ctx):
        return ()
"""


def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, **modules: str) -> Any:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "__init__.py").write_text("", encoding="utf-8")
    for module, type_name in modules.items():
        (folder / f"{module}.py").write_text(PLUGIN.format(name=type_name), encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    __import__(name)
    return sys.modules[name]


def test_strategies_are_discovered_from_the_modules_of_a_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = discover(package(tmp_path, monkeypatch, "madeup_plugins_one", alpha="a", beta="b"))
    assert sorted(found) == ["a", "b"]


def test_two_strategies_of_one_type_name_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = package(tmp_path, monkeypatch, "madeup_plugins_two", alpha="a", beta="a")
    with pytest.raises(StrategyError, match="two strategies.*'a'"):
        discover(made)


def test_the_strategies_package_holds_no_test_strategy() -> None:
    assert "made" not in discover()
