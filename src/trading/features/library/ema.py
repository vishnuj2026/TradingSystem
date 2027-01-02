"""Exponential moving average, factor 2/(n+1), seeded with the SMA of the first n closes.

Warm-up 5n: the seed still shows in the values before that.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from trading.core.events import BarEvent, FeatureValue
from trading.features.base import FeatureBase, check_period, check_series, decimal_context


def _next(previous: Decimal, close: Decimal, period: int) -> Decimal:
    return previous + (close - previous) * 2 / (period + 1)


class Ema(FeatureBase):
    name = "ema"

    def __init__(self, period: int) -> None:
        period = check_period(self.name, period)
        super().__init__(params=(period,), warmup_bars=5 * period)
        self._period = period
        self._count = 0  # of the seed's closes
        self._sum = Decimal(0)
        self._value: Decimal | None = None

    def _step(
        self, bar: BarEvent, deps: Mapping[str, Mapping[str, FeatureValue]]
    ) -> Mapping[str, FeatureValue]:
        if self._value is not None:
            self._value = _next(self._value, bar.close, self._period)
        else:
            self._count += 1
            self._sum += bar.close
            if self._count == self._period:
                self._value = self._sum / self._period
        return {"value": self._value}


def ema_series(bars: Sequence[BarEvent], period: int) -> list[Mapping[str, FeatureValue]]:
    period = check_period(Ema.name, period)
    closes = [bar.close for bar in check_series(bars)]
    out: list[Mapping[str, FeatureValue]] = [{"value": None} for _ in closes[: period - 1]]
    if len(closes) < period:
        return [{"value": None} for _ in closes]
    with decimal_context():
        value = sum(closes[:period], Decimal(0)) / period
        out.append({"value": value})
        for close in closes[period:]:
            value = _next(value, close, period)
            out.append({"value": value})
    return out
