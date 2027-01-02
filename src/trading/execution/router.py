"""Which broker an order goes to (card P5-3). v1 has one; a second goes here."""

from __future__ import annotations

from collections.abc import Sequence

from trading.core.events import ResolvedOrder
from trading.core.interfaces import Broker


class Router:
    def __init__(self, brokers: Sequence[Broker]) -> None:
        if len(brokers) != 1:
            raise ValueError("v1 has exactly one broker")
        self._broker = brokers[0]

    @property
    def broker(self) -> Broker:
        return self._broker

    def broker_for(self, order: ResolvedOrder) -> Broker:
        return self._broker
