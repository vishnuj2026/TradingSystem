"""Typed, immutable events exchanged on the in-process bus (spec section 4.1).

Rules:
- Events are frozen dataclasses. Never mutate; create a new event.
- `ts` is the event time. For market data it is the EXCHANGE timestamp, never arrival time.
- All datetimes are timezone-aware. Prices and money are Decimal. Quantities are int units.
- Instrument references are canonical InstrumentId values only.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from trading.core.types import (
    BrokerName,
    InstrumentId,
    InstrumentSpec,
    OrderStatus,
    OrderType,
    SessionState,
    Severity,
    Side,
    StrategyId,
    Timeframe,
)

# A computed feature output. Multi-output features expose named outputs, for example
# {'value': Decimal, 'trend': 1, 'flipped': True}.
FeatureValue = Decimal | int | bool | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Event:
    ts: datetime

    def __post_init__(self) -> None:
        if self.ts.tzinfo is None:
            raise ValueError(f"{type(self).__name__}.ts must be timezone-aware")


# --- Market data ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class TickEvent(Event):
    instrument_id: InstrumentId
    price: Decimal
    volume_delta: int  # volume since the previous tick from the same source (never negative)
    cumulative_volume: int | None = None
    bid: Decimal | None = None
    ask: Decimal | None = None
    bid_qty: int | None = None
    ask_qty: int | None = None
    open_interest: int | None = None
    recv_ts: datetime
    source: BrokerName


@dataclass(frozen=True, slots=True, kw_only=True)
class BarEvent(Event):
    """A CLOSED bar. `ts` equals `end_ts`. Forming bars are never published."""

    instrument_id: InstrumentId
    timeframe: Timeframe
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    start_ts: datetime
    end_ts: datetime
    open_interest: int | None = None
    last_bid: Decimal | None = None
    last_ask: Decimal | None = None
    source: BrokerName | None = None
    is_backfill: bool = False  # True if filled from broker history rather than built from ticks


@dataclass(frozen=True, slots=True, kw_only=True)
class FeatureEvent(Event):
    """A closed bar with the features computed on it. Keys come from types.feature_key(...)."""

    bar: BarEvent
    values: Mapping[str, Mapping[str, FeatureValue]]  # feature_key -> output name -> value
    ready: Mapping[str, bool]  # feature_key -> warmed up


# --- Orders -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderIntent(Event):
    """What a strategy wants. Exactly one of `spec` (new exposure) or `instrument_id` (exit)."""

    intent_id: str  # unique, the idempotency root
    strategy_id: StrategyId
    side: Side
    lots: int
    order_type: OrderType = OrderType.MARKET
    limit_price: Decimal | None = None
    spec: InstrumentSpec | None = None
    instrument_id: InstrumentId | None = None  # exits use the held instrument, never re-resolve

    def __post_init__(self) -> None:
        Event.__post_init__(self)
        if (self.spec is None) == (self.instrument_id is None):
            raise ValueError("OrderIntent needs exactly one of spec or instrument_id")
        if self.lots <= 0:
            raise ValueError("lots must be positive")
        if self.order_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and self.limit_price is None:
            raise ValueError("limit_price required for limit orders")


@dataclass(frozen=True, slots=True, kw_only=True)
class ResolvedOrder(Event):
    """Frozen after resolution. Retries, modifies and cancels reuse it; nothing re-resolves."""

    intent: OrderIntent
    instrument_id: InstrumentId
    quantity: int  # lots * lot_size, in units
    lot_size: int
    client_tag: str  # a hash of intent_id (execution/tags.py)
    spot_at_resolution: Decimal | None = None
    matched_value: Decimal | None = None  # premium or delta that a target rule matched


@dataclass(frozen=True, slots=True, kw_only=True)
class ResolutionReject(Event):
    intent_id: str
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RiskReject(Event):
    intent_id: str
    check: str  # name of the failed check
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderUpdate(Event):
    order_id: str
    intent_id: str
    client_tag: str
    broker: BrokerName
    instrument_id: InstrumentId
    status: OrderStatus
    filled_qty: int = 0
    avg_price: Decimal | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class FillEvent(Event):
    fill_id: str
    order_id: str
    intent_id: str
    strategy_id: StrategyId
    broker: BrokerName
    instrument_id: InstrumentId
    side: Side
    quantity: int
    price: Decimal
    fees: Decimal = Decimal(0)


# --- Operational ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class FeedSwitched(Event):
    from_source: BrokerName | None
    to_source: BrokerName
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionStatusChanged(Event):
    broker: BrokerName
    state: SessionState
    expires_at: datetime | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class KillSwitchTriggered(Event):
    reason: str
    triggered_by: str  # 'operator', 'max_loss', 'feed_fault', ...


@dataclass(frozen=True, slots=True, kw_only=True)
class SystemAlert(Event):
    severity: Severity
    message: str
    module: str
