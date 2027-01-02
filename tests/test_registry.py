"""The feature registry (card P3-3). Every bar here is made up."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from tests.test_features import BARS, THREE
from trading.core.events import FeatureValue
from trading.core.types import InstrumentId, Need, Timeframe, feature_key
from trading.features.base import FeatureError
from trading.features.library.supertrend import supertrend_series
from trading.features.registry import FeatureRegistry

A, B = InstrumentId("NSE:AAA"), InstrumentId("NSE:BBB")
M5, M15 = Timeframe("5m"), Timeframe("15m")
V1 = "supertrend(10,3)"


def need(
    *features: str, instrument: InstrumentId = A, timeframe: Timeframe = M5
) -> Need:
    return Need(instrument, timeframe, features)


def labels(
    registry: FeatureRegistry, instrument: InstrumentId = A, tf: Timeframe = M5
) -> list[str]:
    return [feature.label for feature in registry.features(instrument, tf)]


def test_two_strategies_share_one_instance() -> None:
    registry = FeatureRegistry([need("sma(20)", "atr(10)"), need("sma(20)", "sma(20)")])
    assert labels(registry) == ["sma(20)", "atr(10)"]
    assert set(registry.keys()) == {
        feature_key(A, M5, "sma(20)"), feature_key(A, M5, "atr(10)")
    }


def test_each_series_has_its_own_instances() -> None:
    registry = FeatureRegistry(
        [need("sma(20)"), need("sma(20)", timeframe=M15), need("sma(20)", instrument=B)]
    )
    three = {
        id(registry.get(feature_key(i, t, "sma(20)"))) for i, t in ((A, M5), (A, M15), (B, M5))
    }
    assert len(three) == 3
    assert registry.series == ((A, M15), (A, M5), (B, M5))


def test_a_series_with_no_features_is_still_listed() -> None:
    registry = FeatureRegistry([need(instrument=B, timeframe=M15)])
    assert registry.series == ((B, M15),)
    assert registry.features(B, M15) == ()
    assert registry.features(A, M5) == ()


@pytest.mark.parametrize("asked", [(V1,), (V1, "atr(10)"), ("atr(10)", V1)])
def test_supertrend_brings_its_atr_updated_first(asked: tuple[str, ...]) -> None:
    registry = FeatureRegistry([need(*asked)])
    assert labels(registry) == ["atr(10)", V1]


def test_updating_in_registry_order_gives_the_series() -> None:
    registry = FeatureRegistry([need(V1)])
    got: list[Mapping[str, FeatureValue]] = []
    for bar in BARS:
        values: dict[str, Mapping[str, FeatureValue]] = {}
        for feature in registry.features(bar.instrument_id, bar.timeframe):
            values[feature.label] = feature.update(bar, values)
        got.append(values[V1])
    assert got == supertrend_series(BARS, 10, THREE)


def test_decimal_multipliers() -> None:
    registry = FeatureRegistry([need("supertrend(7,2.5)")])
    assert labels(registry) == ["atr(7)", "supertrend(7,2.5)"]


@pytest.mark.parametrize(
    "name",
    [
        "vwap(1)",  # unknown
        "sma",  # no parameters
        "sma()",
        "sma(20,2)",  # wrong number
        "supertrend(10)",
        "sma(0)",  # not positive
        "sma(-1)",
        "supertrend(10,0)",
        "supertrend(10,-3)",
        "supertrend(0,3)",
        "sma(2.5)",
        "sma(020)",  # not the one way of writing it
        "supertrend(10,3.0)",
        "supertrend(10, 3)",
        "SMA(20)",
        "sma(20) ",
        "sma(1000000000)",
        "supertrend(10,1e3)",
    ],
)
def test_a_wrong_name_is_refused_and_named(name: str) -> None:
    with pytest.raises(FeatureError) as refused:
        FeatureRegistry([need("sma(20)"), need(name)])
    assert name in str(refused.value)


def test_odd_text_is_not_repeated_in_the_message() -> None:
    with pytest.raises(FeatureError) as refused:
        FeatureRegistry([need("token=abc def\n" * 20)])
    assert "token" not in str(refused.value)
