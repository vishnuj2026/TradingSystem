"""Average true range: Wilder smoothing, seeded with the mean of the first n true ranges.

The true range uses the previous close, also across a night, a pause or a missing bar. The first
bar has no previous close: its range is high - low. Warm-up 5n.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from trading.core.events import BarEvent, FeatureValue
from trading.features.base import FeatureBase, check_period, check_series, decimal_context


def _true_range(bar: BarEvent, previous_close: Decimal | None) -> Decimal:
    if previous_close is None:
        return bar.high - bar.low
    return max(bar.high - bar.low, abs(bar.high - previous_close), abs(bar.low - previous_close))


def _next(previous: Decimal, true_range: Decimal, period: int) -> Decimal:
    return (previous * (period - 1) + true_range) / period


class Atr(FeatureBase):
    name = "atr"

    def __init__(self, period: int) -> None:
        period = check_period(self.name, period)
        super().__init__(params=(period,), warmup_bars=5 * period)
        self._period = period
        self._count = 0  # of the seed's ranges
        self._sum = Decimal(0)
        self._close: Decimal | None = None
        self._value: Decimal | None = None

    def _step(
        self, bar: BarEvent, deps: Mapping[str, Mapping[str, FeatureValue]]
    ) -> Mapping[str, FeatureValue]:
        true_range = _true_range(bar, self._close)
        self._close = bar.close
        if self._value is not None:
            self._value = _next(self._value, true_range, self._period)
        else:
            self._count += 1
            self._sum += true_range
            if self._count == self._period:
                self._value = self._sum / self._period
        return {"value": self._value}


def atr_series(bars: Sequence[BarEvent], period: int) -> list[Mapping[str, FeatureValue]]:
    period = check_period(Atr.name, period)
    check_series(bars)
    with decimal_context():
        ranges = [_true_range(b, bars[i - 1].close if i else None) for i, b in enumerate(bars)]
        out: list[Mapping[str, FeatureValue]] = [{"value": None} for _ in ranges[: period - 1]]
        if len(ranges) < period:
            return [{"value": None} for _ in ranges]
        value = sum(ranges[:period], Decimal(0)) / period
        out.append({"value": value})
        for true_range in ranges[period:]:
            value = _next(value, true_range, period)
            out.append({"value": value})
    return out
