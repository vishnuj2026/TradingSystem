"""Plain data models used in interface signatures. Immutable, no behaviour.

Imports types and events only. Interfaces import this module, never the reverse.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from trading.core.events import ResolutionReject, ResolvedOrder
from trading.core.types import (
    BrokerName,
    FeedState,
    InstrumentId,
    StrategyId,
)


@dataclass(frozen=True, slots=True)
class BrokerInstrument:
    """Broker-side identity of a canonical instrument. Used only inside adapters."""

    broker: BrokerName
    instrument_id: InstrumentId
    exchange: str
    broker_symbol: str
    broker_token: str
    lot_size: int
    tick_size: Decimal


@dataclass(frozen=True, slots=True)
class Session:
    """An authenticated broker session. Secrets are excluded from repr to keep them out of logs."""

    broker: BrokerName
    expires_at: datetime
    access_token: str = field(repr=False)
    headers: Mapping[str, str] = field(repr=False, default_factory=dict)


@dataclass(frozen=True, slots=True)
class TradingSession:
    """One trading session of an exchange. open is included, close is not."""

    exchange: str
    day: date
    open: datetime
    close: datetime


@dataclass(frozen=True, slots=True)
class FeedHealth:
    source: BrokerName
    state: FeedState
    last_message_ts: datetime | None
    lag_ms: int | None = None


@dataclass(frozen=True, slots=True)
class BrokerOrderAck:
    broker: BrokerName
    client_tag: str
    accepted: bool
    broker_order_id: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Position:
    """Signed quantity in units: positive long, negative short."""

    instrument_id: InstrumentId
    broker: BrokerName
    strategy_id: StrategyId | None  # None for broker-reported positions
    quantity: int
    avg_price: Decimal
    realised_pnl: Decimal = Decimal(0)
    unrealised_pnl: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True)
class Margin:
    available: Decimal
    used: Decimal


@dataclass(frozen=True, slots=True)
class Approved:
    """Risk approval. `orders` holds child orders when the parent was sliced (freeze quantity)."""

    orders: tuple[ResolvedOrder, ...]


@dataclass(frozen=True, slots=True)
class Rejected:
    check: str
    reason: str


RiskDecision = Approved | Rejected
ResolutionResult = ResolvedOrder | ResolutionReject
