"""The safety net and the orders that flatten (cards P5-2 and P5-3).

The safety net is a critical timer on the injected clock: at its time on each session day it asks
the order manager to close what is held. A run that starts after that time, with the session still
open, does it at once. A flatten order is built from the held instrument_id alone: no strategy, no
feature and no contract resolver is asked.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from functools import partial

from trading.core.clock import EXCHANGE_TZ
from trading.core.events import OrderIntent, ResolvedOrder
from trading.core.interfaces import Clock
from trading.core.models import TradingSession
from trading.core.types import InstrumentId, OrderType, Side, StrategyId
from trading.execution.tags import order_tag


class SafetyNet:
    def __init__(
        self,
        *,
        clock: Clock,
        at: time,
        session_on: Callable[[date], TradingSession | None],
        fire: Callable[[], None],
    ) -> None:
        self._clock = clock
        self._at = at
        self._session_on = session_on
        self._fire = fire

    def start(self) -> None:
        now = self._clock.now().astimezone(EXCHANGE_TZ)
        due = datetime.combine(now.date(), self._at, EXCHANGE_TZ)
        if due <= now:
            session = self._session_on(now.date())
            if session is None or now >= session.close:
                due += timedelta(days=1)
        self._arm(due)

    def _arm(self, due: datetime) -> None:
        when = max(due, self._clock.now())
        self._clock.call_at(when, partial(self._due, due), critical=True)

    def _due(self, due: datetime) -> None:
        self._arm(due + timedelta(days=1))  # first, so that a failure does not end the net
        now = self._clock.now()
        session = self._session_on(due.date())
        if session is not None and session.open <= now < session.close:
            self._fire()


def flatten_order(
    *,
    instrument_id: InstrumentId,
    strategy_id: StrategyId,
    side: Side,
    quantity: int,
    lot_size: int,
    now: datetime,
    sequence: int,
) -> ResolvedOrder:
    """A market order for `quantity` units. Less than a lot goes as it is held."""
    intent_id = f"flatten|{strategy_id}|{instrument_id}|{now.isoformat()}|{sequence}"
    intent = OrderIntent(
        ts=now,
        intent_id=intent_id,
        strategy_id=strategy_id,
        side=side,
        lots=max(1, quantity // lot_size),
        order_type=OrderType.MARKET,
        instrument_id=instrument_id,
    )
    return ResolvedOrder(
        ts=now,
        intent=intent,
        instrument_id=instrument_id,
        quantity=quantity,
        lot_size=lot_size,
        client_tag=order_tag(intent_id),
    )
