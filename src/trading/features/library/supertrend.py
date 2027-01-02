"""Supertrend(p, m), design spec 5.8: bands at hl2 +- m * ATR(p) that only tighten.

- The final upper band only moves down unless the previous close was above it; the final lower
  band only moves up unless the previous close was below it.
- The trend flips when the close crosses this bar's final band.
- On the first bar with an ATR the trend is up if the close is above hl2, else down (decision 85).

Outputs `value` (the band the trend rides), `trend` (1 up, -1 down) and `flipped`; all None before
there is an ATR. Warm-up 5p.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from trading.core.events import BarEvent, FeatureValue
from trading.features.base import (
    FeatureBase,
    FeatureError,
    check_period,
    check_series,
    decimal_context,
    label_of,
)
from trading.features.library.atr import Atr, atr_series


@dataclass(frozen=True, slots=True)
class _State:
    upper: Decimal
    lower: Decimal
    close: Decimal
    trend: int


_NOTHING: Mapping[str, FeatureValue] = {"value": None, "trend": None, "flipped": None}


def _check_multiplier(multiplier: object) -> Decimal:
    if not isinstance(multiplier, Decimal) or not multiplier.is_finite() or multiplier <= 0:
        raise FeatureError("supertrend: the multiplier must be a positive Decimal")
    return multiplier


def _next(previous: _State | None, bar: BarEvent, atr: Decimal, multiplier: Decimal) -> _State:
    middle = (bar.high + bar.low) / 2
    upper = middle + multiplier * atr
    lower = middle - multiplier * atr
    if previous is None:
        return _State(upper, lower, bar.close, 1 if bar.close > middle else -1)
    if not (upper < previous.upper or previous.close > previous.upper):
        upper = previous.upper
    if not (lower > previous.lower or previous.close < previous.lower):
        lower = previous.lower
    trend = previous.trend
    if (trend == -1 and bar.close > upper) or (trend == 1 and bar.close < lower):
        trend = -trend
    return _State(upper, lower, bar.close, trend)


def _outputs(previous: _State | None, state: _State) -> Mapping[str, FeatureValue]:
    return {
        "value": state.lower if state.trend == 1 else state.upper,
        "trend": state.trend,
        "flipped": previous is not None and state.trend != previous.trend,
    }


class Supertrend(FeatureBase):
    name = "supertrend"

    def __init__(self, period: int, multiplier: Decimal) -> None:
        period = check_period(self.name, period)
        multiplier = _check_multiplier(multiplier)
        super().__init__(params=(period, multiplier), warmup_bars=5 * period)
        self._multiplier = multiplier
        self._atr = label_of(Atr.name, (period,))
        self._state: _State | None = None

    @property
    def requires(self) -> tuple[str, ...]:
        return (self._atr,)

    def _step(
        self, bar: BarEvent, deps: Mapping[str, Mapping[str, FeatureValue]]
    ) -> Mapping[str, FeatureValue]:
        atr = deps[self._atr]["value"]
        if not isinstance(atr, Decimal):
            return _NOTHING
        previous, self._state = self._state, _next(self._state, bar, atr, self._multiplier)
        return _outputs(previous, self._state)


def supertrend_series(
    bars: Sequence[BarEvent], period: int, multiplier: Decimal
) -> list[Mapping[str, FeatureValue]]:
    multiplier = _check_multiplier(multiplier)
    ranges = atr_series(check_series(bars), period)
    out: list[Mapping[str, FeatureValue]] = []
    state: _State | None = None
    with decimal_context():
        for bar, each in zip(bars, ranges, strict=True):
            atr = each["value"]
            if not isinstance(atr, Decimal):
                out.append(_NOTHING)
                continue
            previous, state = state, _next(state, bar, atr, multiplier)
            out.append(_outputs(previous, state))
    return out
