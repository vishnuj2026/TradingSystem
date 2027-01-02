"""SMA, EMA, ATR and Supertrend (card P3-2). Every bar here is made up."""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from tests import features_reference as reference
from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent, FeatureValue
from trading.core.types import InstrumentId, Timeframe
from trading.features.base import FeatureBase, FeatureError
from trading.features.library.atr import Atr, atr_series
from trading.features.library.ema import Ema, ema_series
from trading.features.library.sma import Sma, sma_series
from trading.features.library.supertrend import Supertrend, supertrend_series

Values = list[Mapping[str, FeatureValue]]
THREE = Decimal(3)
CLOSE_ENOUGH = Fraction(1, 10**15)


def make_bar(
    end: datetime, open_: Decimal, high: Decimal, low: Decimal, close: Decimal, volume: int = 100
) -> BarEvent:
    return BarEvent(
        ts=end, instrument_id=InstrumentId("NSE:AAA"), timeframe=Timeframe("5m"), open=open_,
        high=high, low=low, close=close, volume=volume, start_ts=end - timedelta(minutes=5),
        end_ts=end,
    )


def made_up(days: int, seed: int = 7) -> list[BarEvent]:
    """75 five-minute bars a day in 0.05 steps, with a gap every night, a flat stretch on the
    third day and a drift that changes direction, so the trend flips."""
    rng = random.Random(seed)
    step = Decimal("0.05")
    price = Decimal("22000.00")
    bars: list[BarEvent] = []
    for day in range(days):
        start = datetime(2027, 1, 4, 9, 15, tzinfo=EXCHANGE_TZ) + timedelta(days=day)
        price += step * rng.randint(-3000, 3000)  # over night
        for n in range(75):
            end = start + timedelta(minutes=5 * (n + 1))
            if day == 2 and 20 <= n < 45:
                bars.append(make_bar(end, price, price, price, price))
                continue
            drift = 120 if (len(bars) // 90) % 2 == 0 else -120
            open_ = price
            price = open_ + step * (drift + rng.randint(-400, 400))
            high = max(open_, price) + step * rng.randint(0, 200)
            low = min(open_, price) - step * rng.randint(0, 200)
            bars.append(make_bar(end, open_, high, low, price))
    return bars


def run(bars: Sequence[BarEvent], feature: FeatureBase, *needs: FeatureBase) -> Values:
    """Bar by bar, giving the feature what it requires, as the engine will."""
    out: Values = []
    for each in bars:
        deps = {need.label: need.update(each, {}) for need in needs}
        out.append(feature.update(each, deps))
    return out


def run_supertrend(bars: Sequence[BarEvent], period: int, multiplier: Decimal) -> Values:
    return run(bars, Supertrend(period, multiplier), Atr(period))


def hlc(bars: Sequence[BarEvent]) -> list[reference.HLC]:
    return [(b.high, b.low, b.close) for b in bars]


def assert_line(values: Values, line: reference.Line) -> None:
    assert len(values) == len(line)
    for i, (got, wanted) in enumerate(zip(values, line, strict=True)):
        value = got["value"]
        if wanted is None:
            assert value is None, i
        else:
            assert isinstance(value, Decimal), i
            assert abs(Fraction(value) - wanted) < CLOSE_ENOUGH, i


BARS = made_up(8)  # 600 bars


@pytest.mark.parametrize("period", [1, 2, 20])
def test_sma_equals_the_reference(period: int) -> None:
    assert_line(run(BARS, Sma(period)), reference.sma(hlc(BARS), period))


@pytest.mark.parametrize("period", [1, 2, 20])
def test_ema_equals_the_reference(period: int) -> None:
    assert_line(run(BARS, Ema(period)), reference.ema(hlc(BARS), period))


@pytest.mark.parametrize("period", [1, 2, 10])
def test_atr_equals_the_reference(period: int) -> None:
    assert_line(run(BARS, Atr(period)), reference.atr(hlc(BARS), period))


@pytest.mark.parametrize(
    ("period", "multiplier"), [(10, THREE), (2, Decimal(1)), (7, Decimal("2.5"))]
)
def test_supertrend_equals_the_reference(period: int, multiplier: Decimal) -> None:
    values = run_supertrend(BARS, period, multiplier)
    wanted = reference.supertrend(hlc(BARS), period, multiplier)
    assert sum(bool(v["flipped"]) for v in values) >= 4
    assert_line(values, [None if w is None else w[0] for w in wanted])
    assert [(v["trend"], v["flipped"]) for v in values] == [
        (None, None) if w is None else (w[1], w[2]) for w in wanted
    ]


def test_incremental_equals_the_series_over_a_made_up_year() -> None:
    bars = made_up(250)
    assert run(bars, Sma(20)) == sma_series(bars, 20)
    assert run(bars, Ema(20)) == ema_series(bars, 20)
    assert run(bars, Atr(10)) == atr_series(bars, 10)
    assert run_supertrend(bars, 10, THREE) == supertrend_series(bars, 10, THREE)


def test_volume_changes_nothing() -> None:
    silent = [replace(b, volume=0) for b in BARS]
    assert run(silent, Sma(20)) == run(BARS, Sma(20))
    assert run(silent, Ema(20)) == run(BARS, Ema(20))
    assert run(silent, Atr(10)) == run(BARS, Atr(10))
    assert run_supertrend(silent, 10, THREE) == run_supertrend(BARS, 10, THREE)


# Supertrend(2,1) worked by hand: high, low, close -> TR, ATR(2), value, trend, flipped.
WORKED = [
    ("12", "8", "11", None, None, None),  # TR 4
    ("13", "11", "12.5", "9", 1, False),  # TR 2, ATR 3; first ATR bar, close above hl2 12
    ("14", "12", "13.5", "10.5", 1, False),  # TR 2, ATR 2.5
    ("16", "14", "15.5", "12.5", 1, False),  # TR 2.5, ATR 2.5
    ("16", "13", "13", "12.5", 1, False),  # TR 3, ATR 2.75; lower band held
    ("13", "9", "9.5", "14.375", -1, True),  # TR 4, ATR 3.375; close under 12.5
    ("10", "8", "9", "11.6875", -1, False),  # TR 2, ATR 2.6875
    ("15", "11", "14.5", "8.65625", 1, True),  # TR 6, ATR 4.34375; close over 11.6875
]


def worked_bars() -> list[BarEvent]:
    start = datetime(2027, 1, 4, 9, 15, tzinfo=EXCHANGE_TZ)
    return [
        make_bar(
            start + timedelta(minutes=5 * (i + 1)), Decimal(close), Decimal(high), Decimal(low),
            Decimal(close),
        )
        for i, (high, low, close, *_) in enumerate(WORKED)
    ]


def test_supertrend_worked_example() -> None:
    wanted = [
        {"value": None if v is None else Decimal(v), "trend": trend, "flipped": flipped}
        for *_, v, trend, flipped in WORKED
    ]
    assert run_supertrend(worked_bars(), 2, Decimal(1)) == wanted
    assert supertrend_series(worked_bars(), 2, Decimal(1)) == wanted


def test_the_trend_starts_down_when_the_close_is_not_above_hl2() -> None:
    bars = worked_bars()[:1] + [replace(worked_bars()[1], close=Decimal(12))]  # hl2 is 12
    assert run_supertrend(bars, 2, Decimal(1))[1] == {
        "value": Decimal(15), "trend": -1, "flipped": False,
    }


def test_names_warmups_and_requirements() -> None:
    features = [Sma(20), Ema(20), Atr(10), Supertrend(10, THREE)]
    assert [f.label for f in features] == ["sma(20)", "ema(20)", "atr(10)", "supertrend(10,3)"]
    assert [f.warmup() for f in features] == [20, 100, 50, 50]
    assert [f.requires for f in features] == [(), (), (), ("atr(10)",)]
    assert Supertrend(7, Decimal("2.50")).label == "supertrend(7,2.5)"
    assert Supertrend(7, Decimal(30)).label == "supertrend(7,30)"
    assert not any(f.resets_each_session for f in features)


@pytest.mark.parametrize("period", [0, -3])
def test_a_wrong_period_is_refused(period: int) -> None:
    for make in (Sma, Ema, Atr):
        with pytest.raises(FeatureError):
            make(period)
    with pytest.raises(FeatureError):
        Supertrend(period, THREE)
    with pytest.raises(FeatureError):
        sma_series(BARS, period)


@pytest.mark.parametrize("multiplier", [Decimal(0), Decimal(-1), Decimal("NaN"), 3.0, 3])
def test_a_wrong_multiplier_is_refused(multiplier: object) -> None:
    with pytest.raises(FeatureError):
        Supertrend(10, multiplier)  # type: ignore[arg-type]
