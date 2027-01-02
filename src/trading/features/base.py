"""What every feature shares (card P3-1).

A feature takes the closed bars of one instrument and one timeframe, oldest first. A bar that is
not newer than the last one, or of another series, is refused and changes nothing. Both forms of a
feature, bar by bar and over a whole series, compute inside `decimal_context()` in the same order,
so they match exactly. A session-reset feature is reset by making a new instance.

Outputs are None until the value they name is defined; `is_ready` says when they can be relied on.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext

from trading.core.errors import SafeMessageError
from trading.core.events import BarEvent, FeatureValue
from trading.core.interfaces import Feature
from trading.core.types import InstrumentId, Timeframe

_CONTEXT = Context(prec=28, rounding=ROUND_HALF_EVEN)


class FeatureError(SafeMessageError):
    """A feature was set up or fed wrongly. Messages hold feature names, never a value."""


@contextmanager
def decimal_context() -> Iterator[None]:
    """The one context all feature arithmetic runs in, whatever the caller has set."""
    with localcontext(_CONTEXT):
        yield


def check_period(name: str, period: object) -> int:
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise FeatureError(f"{name}: a period must be a positive whole number")
    return period


def label_of(name: str, params: Sequence[int | Decimal]) -> str:
    """'sma(20)', 'supertrend(10,3)': the name a strategy asks for."""
    parts = (format(p.normalize(), "f") if isinstance(p, Decimal) else str(p) for p in params)
    return f"{name}({','.join(parts)})"


def _follows(
    bar: BarEvent, series: tuple[InstrumentId, Timeframe] | None, last: datetime | None
) -> bool:
    if series is not None and (bar.instrument_id, bar.timeframe) != series:
        return False
    return last is None or bar.end_ts > last


def check_series(bars: Sequence[BarEvent]) -> Sequence[BarEvent]:
    """The same refusals as the bar-by-bar form, for the whole-series functions."""
    series: tuple[InstrumentId, Timeframe] | None = None
    last: datetime | None = None
    for bar in bars:
        if not _follows(bar, series, last):
            raise FeatureError("a series must be one instrument and timeframe, oldest bar first")
        series, last = (bar.instrument_id, bar.timeframe), bar.end_ts
    return bars


class FeatureBase(Feature):
    """One instance per (instrument, timeframe, feature with its parameters)."""

    def __init__(self, *, params: tuple[int | Decimal, ...], warmup_bars: int) -> None:
        self._label = label_of(self.name, params)
        self._warmup = warmup_bars
        self._seen = 0  # counted up to the warm-up only
        self._series: tuple[InstrumentId, Timeframe] | None = None
        self._last_end: datetime | None = None

    @property
    def label(self) -> str:
        return self._label

    def warmup(self) -> int:
        return self._warmup

    @property
    def is_ready(self) -> bool:
        return self._seen >= self._warmup

    def update(
        self, bar: BarEvent, deps: Mapping[str, Mapping[str, FeatureValue]]
    ) -> Mapping[str, FeatureValue]:
        if not _follows(bar, self._series, self._last_end):
            raise FeatureError(f"{self._label}: a bar of another series, or not newer")
        for wanted in self.requires:
            if wanted not in deps:
                raise FeatureError(f"{self._label}: no values of {wanted} were given")
        with decimal_context():
            outputs = self._step(bar, deps)
        self._series, self._last_end = (bar.instrument_id, bar.timeframe), bar.end_ts
        self._seen = min(self._seen + 1, self._warmup)
        return outputs

    @abstractmethod
    def _step(
        self, bar: BarEvent, deps: Mapping[str, Mapping[str, FeatureValue]]
    ) -> Mapping[str, FeatureValue]:
        """One accepted bar, inside `decimal_context()`. Keep no state that grows."""
