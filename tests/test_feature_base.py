"""The feature contract and its shared base (card P3-1)."""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal, localcontext

import pytest

from trading.core.clock import EXCHANGE_TZ
from trading.core.errors import SafeMessageError
from trading.core.events import BarEvent, FeatureValue
from trading.core.interfaces import Feature
from trading.core.types import InstrumentId, Timeframe
from trading.features.base import (
    FeatureBase,
    FeatureError,
    check_period,
    check_series,
    decimal_context,
)

START = datetime(2027, 1, 4, 9, 15, tzinfo=EXCHANGE_TZ)
A = InstrumentId("NSE:AAA")
M5 = Timeframe("5m")


def bar(
    index: int,
    close: str | int = 100,
    instrument: InstrumentId = A,
    timeframe: Timeframe = M5,
) -> BarEvent:
    start = START + timedelta(minutes=5 * index)
    end = start + timedelta(minutes=5)
    price = Decimal(close)
    return BarEvent(
        ts=end, instrument_id=instrument, timeframe=timeframe, open=price, high=price,
        low=price, close=price, volume=1, start_ts=start, end_ts=end,
    )


def smooth(previous: Decimal | None, close: Decimal) -> Decimal:
    """A made-up recursive value whose division does not come out even."""
    return close if previous is None else (previous * 2 + close) / 3


class _Thirds(FeatureBase):
    name = "thirds"

    def __init__(self, period: int = 3) -> None:
        super().__init__(params=(check_period("thirds", period),), warmup_bars=period)
        self._value: Decimal | None = None

    def _step(
        self, bar: BarEvent, deps: Mapping[str, Mapping[str, FeatureValue]]
    ) -> Mapping[str, FeatureValue]:
        self._value = smooth(self._value, bar.close)
        return {"value": self._value}


class _BuiltOn(_Thirds):
    @property
    def requires(self) -> tuple[str, ...]:
        return ("thirds(3)",)


def thirds_series(bars: Sequence[BarEvent]) -> list[dict[str, FeatureValue]]:
    out: list[dict[str, FeatureValue]] = []
    value: Decimal | None = None
    with decimal_context():
        for each in check_series(bars):
            value = smooth(value, each.close)
            out.append({"value": value})
    return out


def test_requires_is_read_from_the_instance() -> None:
    class Other(_Thirds):
        def __init__(self, period: int) -> None:
            super().__init__(period)
            self._wanted = f"atr({period})"

        @property
        def requires(self) -> tuple[str, ...]:
            return (self._wanted,)

    assert _Thirds().requires == ()
    assert Other(10).requires == ("atr(10)",)
    assert Other(7).requires == ("atr(7)",)
    assert isinstance(Feature.__dict__["requires"], property)


def test_label_names_the_parameters() -> None:
    assert _Thirds(20).label == "thirds(20)"


def test_bar_by_bar_equals_the_series() -> None:
    bars = [bar(i, 100 + (i * 7) % 11) for i in range(200)]
    feature = _Thirds()
    assert [feature.update(each, {}) for each in bars] == thirds_series(bars)


def test_the_result_does_not_depend_on_the_caller_decimal_context() -> None:
    bars = [bar(i, 100 + i % 5) for i in range(30)]
    feature = _Thirds()
    with localcontext() as context:
        context.prec = 3
        values = [feature.update(each, {}) for each in bars]
    assert values == thirds_series(bars)


def test_ready_from_the_warmup_bar_on() -> None:
    feature = _Thirds(3)
    assert feature.warmup() == 3
    seen = []
    for i in range(5):
        seen.append(feature.is_ready)
        feature.update(bar(i), {})
    assert seen == [False, False, False, True, True]
    assert feature.is_ready


@pytest.mark.parametrize(
    "refused",
    [
        bar(1, 500),  # repeated
        bar(0, 500),  # older
        bar(2, 500, instrument=InstrumentId("NSE:BBB")),
        bar(2, 500, timeframe=Timeframe("1m")),
    ],
)
def test_a_bar_out_of_order_is_refused_and_changes_nothing(refused: BarEvent) -> None:
    feature, untouched = _Thirds(), _Thirds()
    for each in (bar(0, 10), bar(1, 20)):
        feature.update(each, {})
        untouched.update(each, {})
    with pytest.raises(FeatureError, match="thirds"):
        feature.update(refused, {})
    assert feature.is_ready == untouched.is_ready
    assert feature.update(bar(2, 31), {}) == untouched.update(bar(2, 31), {})


def test_a_missing_dependency_is_refused_and_changes_nothing() -> None:
    feature = _BuiltOn()
    with pytest.raises(FeatureError, match=r"thirds\(3\)"):
        feature.update(bar(0, 500), {})
    assert feature.update(bar(0, 10), {"thirds(3)": {"value": None}}) == {"value": Decimal(10)}


def test_a_series_out_of_order_is_refused() -> None:
    with pytest.raises(FeatureError):
        check_series([bar(1), bar(0)])
    with pytest.raises(FeatureError):
        check_series([bar(0), bar(1, instrument=InstrumentId("NSE:BBB"))])
    assert check_series([]) == []


@pytest.mark.parametrize("period", [0, -1, True, 2.0, "3"])
def test_a_period_must_be_a_positive_int(period: object) -> None:
    with pytest.raises(FeatureError, match="thirds"):
        check_period("thirds", period)


def test_the_error_is_safe_to_log() -> None:
    assert issubclass(FeatureError, SafeMessageError)


def test_state_does_not_grow_with_the_bars() -> None:
    feature = _Thirds()

    def size() -> int:
        return sum(sys.getsizeof(value) for value in vars(feature).values())

    for i in range(10):
        feature.update(bar(i), {})
    early = size()
    for i in range(10, 3000):
        feature.update(bar(i), {})
    assert size() == early
