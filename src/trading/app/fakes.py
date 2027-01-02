"""Stand-ins for the parts that do not exist yet: the toy loop of Phase 0 (milestone M0).

All data here is made up. Everything kept is bounded.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from trading.core.clock import EXCHANGE_TZ
from trading.core.events import Event, TickEvent
from trading.core.models import Position
from trading.core.types import BrokerName, InstrumentId, StrategyId, cash_id

REPLAY_FEED = "replay"
# Whose hours the replayed instruments keep, until they come from the instrument master.
REPLAY_EXCHANGE = "NSE"
FAKE_START = datetime(2027, 1, 4, 9, 15, tzinfo=EXCHANGE_TZ)
FAKE_INSTRUMENT = cash_id("NSE", "FAKE")
_KEPT = 10_000


def fake_ticks(count: int) -> list[TickEvent]:
    """One tick a second from FAKE_START. The same count always gives the same ticks."""
    ticks = []
    for index in range(count):
        ts = FAKE_START + timedelta(seconds=index)
        ticks.append(
            TickEvent(
                ts=ts,
                instrument_id=FAKE_INSTRUMENT,
                price=Decimal("100.00") + Decimal("0.05") * (index % 5),
                volume_delta=1,
                recv_ts=ts,
                source=BrokerName(REPLAY_FEED),
            )
        )
    return ticks


class EmptyPortfolio:
    """No positions and no profit or loss, until the portfolio exists (card P5-5)."""

    def position(
        self, instrument_id: InstrumentId, strategy_id: StrategyId | None = None
    ) -> Position | None:
        return None

    def positions(self, strategy_id: StrategyId | None = None) -> Sequence[Position]:
        return ()

    def day_pnl(self, strategy_id: StrategyId | None = None) -> Decimal:
        return Decimal(0)


class FakeNotifier:
    """Keeps the alerts that would be sent to the owner."""

    def __init__(self) -> None:
        self.messages: deque[str] = deque(maxlen=100)

    def notify(self, message: str) -> None:
        self.messages.append(message)


class FakeJournal:
    """Keeps the last events in memory. Critical, like the real journal."""

    def __init__(self) -> None:
        self.events: deque[Event] = deque(maxlen=_KEPT)

    def record(self, event: Event) -> None:
        self.events.append(event)


class ToyStrategy:
    """Only counts ticks. Not critical, like a real strategy."""

    def __init__(self) -> None:
        self.ticks_seen = 0
        self.last_tick_ts: datetime | None = None

    def on_tick(self, tick: TickEvent) -> None:
        self.ticks_seen += 1
        self.last_tick_ts = tick.ts
