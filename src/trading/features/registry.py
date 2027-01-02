"""One instance of each feature per series, whoever asks (card P3-3).

Built from the `Need`s of all strategies. Names are read strictly, and there is one way to write
each: `sma(20)`, `ema(20)`, `atr(10)`, `supertrend(10,3)`. A wrong one stops the start. What a
feature requires is added with it and comes before it. The composition root registers `series`
with the hub; this package does not know the hub.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from decimal import Decimal

from trading.core.types import InstrumentId, Need, Timeframe, feature_key
from trading.features.base import FeatureBase, FeatureError
from trading.features.library.atr import Atr
from trading.features.library.ema import Ema
from trading.features.library.sma import Sma
from trading.features.library.supertrend import Supertrend

_NAME = re.compile(r"([a-z]+)\(([0-9.,]*)\)")
_PERIOD = re.compile(r"[1-9][0-9]{0,5}")
_NUMBER = re.compile(r"[0-9]{1,6}(\.[0-9]{1,6})?")
_SAFE_TO_REPEAT = re.compile(r"[A-Za-z0-9_(),. -]{1,40}")
_BY_PERIOD: dict[str, type[Sma] | type[Ema] | type[Atr]] = {"sma": Sma, "ema": Ema, "atr": Atr}


def _make(label: str) -> FeatureBase:
    shown = label if _SAFE_TO_REPEAT.fullmatch(label) else "(a feature name)"
    refused = FeatureError(f"unknown feature or wrong parameters: {shown}")
    match = _NAME.fullmatch(label)
    if match is None:
        raise refused
    name, params = match[1], match[2].split(",")
    if not _PERIOD.fullmatch(params[0]):
        raise refused
    feature: FeatureBase
    if name in _BY_PERIOD and len(params) == 1:
        feature = _BY_PERIOD[name](int(params[0]))
    elif name == Supertrend.name and len(params) == 2 and _NUMBER.fullmatch(params[1]):
        multiplier = Decimal(params[1])
        if not multiplier:
            raise refused
        feature = Supertrend(int(params[0]), multiplier)
    else:
        raise refused
    if feature.label != label:  # so that one series cannot be asked for under two names
        raise FeatureError(f"write the feature {shown} as {feature.label}")
    return feature


class FeatureRegistry:
    def __init__(self, needs: Iterable[Need]) -> None:
        self._features: dict[str, FeatureBase] = {}  # by feature_key
        self._series: dict[tuple[InstrumentId, Timeframe], list[FeatureBase]] = {}
        for need in needs:
            self._series.setdefault((need.instrument, need.timeframe), [])
            for label in need.features:
                self._add(need.instrument, need.timeframe, label)

    def _add(self, instrument: InstrumentId, timeframe: Timeframe, label: str) -> None:
        key = feature_key(instrument, timeframe, label)
        if key in self._features:
            return
        feature = _make(label)
        for required in feature.requires:
            self._add(instrument, timeframe, required)
        self._features[key] = feature
        self._series[instrument, timeframe].append(feature)

    @property
    def series(self) -> tuple[tuple[InstrumentId, Timeframe], ...]:
        """Every (instrument, timeframe) a strategy needs, with features or without."""
        return tuple(sorted(self._series))

    def features(self, instrument: InstrumentId, timeframe: Timeframe) -> Sequence[FeatureBase]:
        """The features of one series, in the order to update them."""
        return tuple(self._series.get((instrument, timeframe), ()))

    def keys(self) -> Sequence[str]:
        return tuple(self._features)

    def get(self, key: str) -> FeatureBase:
        return self._features[key]
