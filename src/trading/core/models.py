"""Plain data models used in interface signatures. Immutable, no behaviour.

Imports types and events only. Interfaces import this module, never the reverse.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from trading.core.events import BarEvent, ResolutionReject, ResolvedOrder
from trading.core.types import (
    BrokerName,
    FeedState,
    InstrumentId,
    InstrumentKind,
    OptionType,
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
class InstrumentRecord:
    """One instrument for one validity period, as the reference database holds it."""

    instrument_id: InstrumentId
    kind: InstrumentKind
    exchange: str
    underlying: str | None  # the name derivatives use, also set on equities and indices
    expiry: date | None  # futures and options
    strike: Decimal | None  # options
    opt_type: OptionType | None  # options
    isin: str | None  # equities
    lot_size: int
    tick_size: Decimal
    valid_from: date  # first refresh date with these values
    valid_to: date | None  # last date, None while still listed
    brokers: tuple[BrokerInstrument, ...]  # one per broker, with that broker's own values


@dataclass(frozen=True, slots=True)
class InstrumentSnapshot:
    """Everything known when a snapshot was taken. A backtest records its id."""

    snapshot_id: str
    taken_at: datetime
    records: tuple[InstrumentRecord, ...]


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


@dataclass(frozen=True, slots=True)
class WriteCounts:
    """What a market data write did, in rows, over the partitions it wrote."""

    replaced: int  # the rows those partitions held before
    written: int  # the rows they hold now


@dataclass(frozen=True, slots=True)
class StoredBar:
    """A bar as the market data store keeps it. `sources` is every feed that went into it, which
    includes `bar.source`. The store refuses a row where it does not.
    """

    bar: BarEvent
    sources: frozenset[BrokerName]
