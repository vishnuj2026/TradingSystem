"""What a strategy plug-in is built from (card P4-1, spec 5.7).

A plug-in is a subclass of PluginStrategy in a module of trading.strategies, with a `type_name`
and a `params_model`. The loader finds it, validates its parameters and builds it.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import ClassVar, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict

from trading.core.errors import SafeMessageError
from trading.core.events import BarEvent, OrderIntent
from trading.core.interfaces import Strategy
from trading.core.types import InstrumentId, InstrumentSpec, Need, Side, StrategyId

Purpose = Literal["entry", "exit"]


class StrategyError(SafeMessageError):
    """A strategy cannot be built, or broke its contract. The message holds no parameter value."""


class StrategyParams(BaseModel):
    """The parameters of one strategy type. Unknown names and wrong types are refused.

    Types are strict. A field that YAML cannot write as its own type, such as a Decimal or a
    tuple, says `Field(strict=False)`.
    """

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


P = TypeVar("P", bound=StrategyParams)


def intent_id(strategy_id: StrategyId, bar_end: datetime, purpose: Purpose, key: str) -> str:
    """`key` is the held instrument id for an exit and the side for an entry (decision 105).

    Built from the signal alone, so a replay gives the same id. Two entries on the same side on
    one bar therefore share an id, and the second is refused.
    """
    return f"{strategy_id}|{bar_end.astimezone(UTC).isoformat()}|{purpose}|{key}"


class PluginStrategy(Strategy, Generic[P]):
    type_name: ClassVar[str]
    params_model: type[P]

    def __init__(self, strategy_id: StrategyId, params: P) -> None:
        self.id = strategy_id
        self.params = params
        self.needs = tuple(self.build_needs(params))

    @abstractmethod
    def build_needs(self, params: P) -> Sequence[Need]:
        """The bars and features asked for, from the parameters."""

    def entry(self, bar: BarEvent, side: Side, spec: InstrumentSpec, lots: int) -> OrderIntent:
        """New exposure, decided on `bar`."""
        return OrderIntent(
            ts=bar.end_ts,
            intent_id=intent_id(self.id, bar.end_ts, "entry", side.value),
            strategy_id=self.id,
            side=side,
            lots=lots,
            spec=spec,
        )

    def exit(
        self, bar: BarEvent, instrument_id: InstrumentId, side: Side, lots: int
    ) -> OrderIntent:
        """Closes what is held, decided on `bar`. The held instrument is never resolved again."""
        return OrderIntent(
            ts=bar.end_ts,
            intent_id=intent_id(self.id, bar.end_ts, "exit", instrument_id),
            strategy_id=self.id,
            side=side,
            lots=lots,
            instrument_id=instrument_id,
        )
