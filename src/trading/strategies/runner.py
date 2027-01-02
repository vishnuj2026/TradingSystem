"""Runs one strategy: what it may read, what reaches it, and what happens when it fails
(card P4-1, spec 5.7).

A strategy that raises, or breaks the intent contract, is disabled for the rest of the run: it
gets no further callback, nothing it returned in that call is published, and one critical alert is
raised. The others carry on. While the feature engine has failed, no strategy is called at all.

The intents are published on the bus. Nothing here turns one into an order.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Any

from trading.core.events import (
    BarEvent,
    FeatureEvent,
    FillEvent,
    OrderIntent,
    SystemAlert,
    TickEvent,
)
from trading.core.interfaces import Clock, EventBus, MarketDataView, PortfolioView
from trading.core.models import Position
from trading.core.types import InstrumentId, OptionType, Severity, StrategyId, Timeframe
from trading.features.engine import FeatureEngine, Values
from trading.strategies.base import PluginStrategy, StrategyError

OptionTypeOf = Callable[[InstrumentId], OptionType | None]
_IDS_KEPT = 10_000
_log = logging.getLogger(__name__)


class _Market:
    """The reading side of the hub, and nothing else of it."""

    def __init__(self, hub: MarketDataView) -> None:
        self._hub = hub

    def mid(self, instrument_id: InstrumentId) -> Decimal | None:
        return self._hub.mid(instrument_id)

    def latest(self, instrument_id: InstrumentId) -> TickEvent | None:
        return self._hub.latest(instrument_id)

    def recent(self, instrument_id: InstrumentId, n: int) -> Sequence[TickEvent]:
        return self._hub.recent(instrument_id, n)

    def bars(
        self, instrument_id: InstrumentId, timeframe: Timeframe, n: int
    ) -> Sequence[BarEvent]:
        return self._hub.bars(instrument_id, timeframe, n)


class _OwnPortfolio:
    """The portfolio of one strategy. It cannot ask about another."""

    def __init__(self, portfolio: PortfolioView, strategy_id: StrategyId) -> None:
        self._portfolio = portfolio
        self._own = strategy_id

    def _scope(self, strategy_id: StrategyId | None) -> StrategyId:
        if strategy_id not in (None, self._own):
            raise ValueError("a strategy sees its own positions only")
        return self._own

    def position(
        self, instrument_id: InstrumentId, strategy_id: StrategyId | None = None
    ) -> Position | None:
        return self._portfolio.position(instrument_id, self._scope(strategy_id))

    def positions(self, strategy_id: StrategyId | None = None) -> Sequence[Position]:
        return self._portfolio.positions(self._scope(strategy_id))

    def day_pnl(self, strategy_id: StrategyId | None = None) -> Decimal:
        return self._portfolio.day_pnl(self._scope(strategy_id))


class _Context:
    def __init__(
        self,
        strategy: PluginStrategy[Any],
        clock: Clock,
        market: MarketDataView,
        portfolio: PortfolioView,
        option_type_of: OptionTypeOf,
    ) -> None:
        self.market: MarketDataView = _Market(market)
        self.portfolio: PortfolioView = _OwnPortfolio(portfolio, strategy.id)
        self.params: Mapping[str, object] = MappingProxyType(strategy.params.model_dump())
        self.log = logging.getLogger(f"trading.strategies.{strategy.id}")
        self._clock = clock
        self._option_type_of = option_type_of

    def now(self) -> datetime:
        return self._clock.now()

    def option_type(self, instrument_id: InstrumentId) -> OptionType | None:
        return self._option_type_of(instrument_id)


class StrategyRunner:
    """The composition root subscribes `gate` to FeatureEvent, and `on_tick` and `on_fill`."""

    def __init__(
        self,
        strategy: PluginStrategy[Any],
        *,
        bus: EventBus,
        features: FeatureEngine,
        clock: Clock,
        market: MarketDataView,
        portfolio: PortfolioView,
        option_type_of: OptionTypeOf,
        on_failure: Callable[[str], None],
    ) -> None:
        self.strategy = strategy
        self.disabled = False
        self._bus = bus
        self._features = features
        self._clock = clock
        self._on_failure = on_failure
        self._context = _Context(strategy, clock, market, portfolio, option_type_of)
        self._instruments = frozenset(need.instrument for need in strategy.needs)
        self._resume_due = False
        self._ids: set[str] = set()
        self._oldest_ids: deque[str] = deque()
        self.gate = features.gate(strategy.needs, self._on_features)

    def start(self) -> None:
        """Before the first bar."""
        self._call("on_start", lambda: self.strategy.on_start(self._context))

    def stop(self) -> None:
        """At the normal end of a run."""
        self._call("on_stop", lambda: self.strategy.on_stop(self._context))

    def await_resume(self) -> None:
        """After a fault reset, once the feature gates are closed: on_resume comes before the
        next bar, and no tick is delivered until then.
        """
        self._resume_due = True

    def on_tick(self, tick: TickEvent) -> None:
        if (
            self._resume_due
            or tick.instrument_id not in self._instruments
            or not self._features.is_ready(self.strategy.needs)
        ):
            return
        self._publish("on_tick", lambda: self.strategy.on_tick(tick, self._context))

    def on_fill(self, fill: FillEvent) -> None:
        if fill.strategy_id == self.strategy.id:
            self._call("on_fill", lambda: self.strategy.on_fill(fill, self._context))

    def _on_features(self, event: FeatureEvent, values: Values) -> None:
        if self._resume_due:
            self._resume_due = False
            self._call("on_resume", lambda: self.strategy.on_resume(self._context))
        self._publish("on_bar", lambda: self.strategy.on_bar(event.bar, values, self._context))

    def _silent(self) -> bool:
        return self.disabled or self._features.failed

    def _call(self, name: str, callback: Callable[[], None]) -> None:
        if self._silent():
            return
        try:
            callback()
        except Exception:
            self._disable(name)

    def _publish(self, name: str, callback: Callable[[], Sequence[OrderIntent]]) -> None:
        if self._silent():
            return
        try:
            intents = self._checked(callback())
        except Exception:
            self._disable(name)
            return
        # Outside the try: a bus that cannot take an intent is not the strategy's fault.
        for intent in intents:
            self._bus.publish(intent)

    def _checked(self, returned: Sequence[OrderIntent]) -> Sequence[OrderIntent]:
        """All of a call's intents are good, or none is published."""
        intents = tuple(returned)
        new: dict[str, None] = {}  # ordered, so that the oldest is forgotten first
        for intent in intents:
            if not isinstance(intent, OrderIntent):
                raise StrategyError("something that is not an OrderIntent was returned")
            if intent.strategy_id != self.strategy.id:
                raise StrategyError("an intent carries another strategy's id")
            if intent.intent_id in new or intent.intent_id in self._ids:
                raise StrategyError("an intent_id was used before")
            new[intent.intent_id] = None
        for used in new:
            self._ids.add(used)
            self._oldest_ids.append(used)
            if len(self._oldest_ids) > _IDS_KEPT:
                self._ids.discard(self._oldest_ids.popleft())
        return intents

    def _disable(self, callback: str) -> None:
        self.disabled = True
        message = (
            f"strategy {self.strategy.id} failed in {callback}; it is disabled for the rest "
            "of the run"
        )
        _log.exception(message)
        self._on_failure(message)
        self._bus.publish(
            SystemAlert(
                ts=self._clock.now(),
                severity=Severity.CRITICAL,
                message=message,
                module=__name__,
            )
        )
