"""Buys options on the Supertrend of an index (card P4-2, spec 5.8). It returns intents only.

On each closed bar of the signal series, in this order:

0. A held instrument with no option type raises `StrategyError`, which disables the strategy. It
   sends nothing then, not even the exit at `exit_time`.

1. From the first bar ending at or after `exit_time`: exit everything held, and enter nothing.
2. A held CE while the trend is down, or a held PE while it is up, is exited. This reads `trend`,
   not `flipped`, so a flip hidden by a hole is still acted on (decision 87).
3. Only on a bar with `flipped`: buy a CE on a flip up, a PE on a flip down if both sides are
   traded. Not after `entry_cutoff`, nor with `bars_since_gap` below `bars_after_gap`, nor if
   that side is held.

The strategy keeps no state: what it holds is read from the portfolio on every bar, never
remembered, so a rejected order leaves it flat and a restart changes nothing.

An exit asks for the configured `lots`: a position counts units, and a strategy has no lot size.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import time
from decimal import Decimal
from typing import Literal

from pydantic import Field

from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent, FeatureValue, OrderIntent
from trading.core.interfaces import Context
from trading.core.types import (
    AtmOffset,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    Need,
    OptionType,
    Side,
    StrategyId,
    Timeframe,
    feature_key,
)
from trading.features.base import label_of
from trading.features.library.supertrend import Supertrend
from trading.strategies.base import PluginStrategy, StrategyError, StrategyParams

# NSE and BSE index hours. Bars are counted from the open, and the last one ends at the close.
_OPEN = 9 * 60 + 15
_CLOSE = 15 * 60 + 30
_CLOCK_TIME = r"^([01]\d|2[0-3]):[0-5]\d$"


class SupertrendParams(StrategyParams):
    """Every one is required. Times are Asia/Kolkata, as "HH:MM" in quotes."""

    instrument: str = Field(pattern=r"^[A-Z]+:[A-Z0-9&-]+$")  # the index, as NSE:NIFTY50
    underlying: str = Field(pattern=r"^[A-Z0-9&-]+$")  # the name its options use, as NIFTY
    timeframe: str = Field(pattern=r"^[1-9]\d*[mh]$")
    period: int = Field(gt=0)
    multiplier: Decimal = Field(gt=0, strict=False)
    lots: int = Field(gt=0)
    expiry_rule: Literal[
        "weekly_nearest", "weekly_next", "monthly_nearest", "monthly_next_distinct"
    ]
    strike_rule: Literal["ATM"]
    trade_both_sides: bool
    entry_cutoff: str = Field(pattern=_CLOCK_TIME)
    exit_time: str = Field(pattern=_CLOCK_TIME)
    bars_after_gap: int = Field(ge=0)


def _minutes(clock: str) -> int:
    return int(clock[:2]) * 60 + int(clock[3:])


def _is_bar_end(minute: int, timeframe: str) -> bool:
    length = int(timeframe[:-1]) * (60 if timeframe.endswith("h") else 1)
    return minute == _CLOSE or (_OPEN < minute < _CLOSE and (minute - _OPEN) % length == 0)


class SupertrendLong(PluginStrategy[SupertrendParams]):
    type_name = "supertrend"
    params_model = SupertrendParams

    def __init__(self, strategy_id: StrategyId, params: SupertrendParams) -> None:
        cutoff, leaving = _minutes(params.entry_cutoff), _minutes(params.exit_time)
        if cutoff >= leaving:
            raise StrategyError(f"strategy {strategy_id}: entry_cutoff must be before exit_time")
        if not _is_bar_end(leaving, params.timeframe):
            raise StrategyError(
                f"strategy {strategy_id}: exit_time is not a bar end of the timeframe"
            )
        self._cutoff = time(*divmod(cutoff, 60))
        self._leaving = time(*divmod(leaving, 60))
        self._instrument = InstrumentId(params.instrument)
        self._label = label_of(Supertrend.name, (params.period, params.multiplier))
        self._key = feature_key(self._instrument, Timeframe(params.timeframe), self._label)
        super().__init__(strategy_id, params)

    def build_needs(self, params: SupertrendParams) -> Sequence[Need]:
        return (Need(self._instrument, Timeframe(params.timeframe), (self._label,)),)

    def underlyings(self) -> Sequence[str]:
        return (self.params.underlying,)

    def on_bar(
        self, bar: BarEvent, features: Mapping[str, Mapping[str, FeatureValue]], ctx: Context
    ) -> Sequence[OrderIntent]:
        # Long positions only: selling what is not held would open a position.
        held = sorted(
            p.instrument_id for p in ctx.portfolio.positions(self.id) if p.quantity > 0
        )
        sides = {each: ctx.option_type(each) for each in held}
        if None in sides.values():
            raise StrategyError(f"strategy {self.id}: a held instrument is not an option")
        end = bar.end_ts.astimezone(EXCHANGE_TZ).time()
        if end >= self._leaving:
            return tuple(self._out(bar, each) for each in held)

        signal = features[self._key]
        trend = signal["trend"]
        if trend is None:
            return ()
        wanted = OptionType.CE if trend == 1 else OptionType.PE
        opposite = OptionType.PE if wanted is OptionType.CE else OptionType.CE
        intents = [self._out(bar, each) for each, side in sides.items() if side is opposite]
        since = signal["bars_since_gap"]
        assert isinstance(since, int)
        if (
            signal["flipped"]
            and (wanted is OptionType.CE or self.params.trade_both_sides)
            and wanted not in sides.values()
            and end <= self._cutoff
            and since >= self.params.bars_after_gap
        ):
            intents.append(self._into(bar, wanted))
        return tuple(intents)

    def _into(self, bar: BarEvent, opt_type: OptionType) -> OrderIntent:
        spec = InstrumentSpec(
            underlying=self.params.underlying,
            kind=InstrumentKind.OPT,
            opt_type=opt_type,
            expiry_rule=self.params.expiry_rule,
            strike_rule=AtmOffset(0),
        )
        return self.entry(bar, Side.BUY, spec, self.params.lots)

    def _out(self, bar: BarEvent, instrument_id: InstrumentId) -> OrderIntent:
        return self.exit(bar, instrument_id, Side.SELL, self.params.lots)
