"""Simple moving average: the mean of the last n closes. Warm-up n."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from decimal import Decimal

from trading.core.events import BarEvent, FeatureValue
from trading.features.base import FeatureBase, check_period, check_series, decimal_context


class Sma(FeatureBase):
    name = "sma"

    def __init__(self, period: int) -> None:
        period = check_period(self.name, period)
        super().__init__(params=(period,), warmup_bars=period)
        self._period = period
        self._closes: deque[Decimal] = deque(maxlen=period)

    def _step(
        self, bar: BarEvent, deps: Mapping[str, Mapping[str, FeatureValue]]
    ) -> Mapping[str, FeatureValue]:
        self._closes.append(bar.close)
        if len(self._closes) < self._period:
            return {"value": None}
        return {"value": sum(self._closes, Decimal(0)) / self._period}


def sma_series(bars: Sequence[BarEvent], period: int) -> list[Mapping[str, FeatureValue]]:
    period = check_period(Sma.name, period)
    closes = [bar.close for bar in check_series(bars)]
    with decimal_context():
        return [
            {
                "value": sum(closes[i + 1 - period : i + 1], Decimal(0)) / period
                if i + 1 >= period
                else None
            }
            for i in range(len(closes))
        ]
