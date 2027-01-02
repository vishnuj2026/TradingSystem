"""Module boundaries. Implementations live elsewhere; code against these signatures.

Conventions:
- ABC for things the engine implements or swaps per mode (Clock, FeedAdapter, Broker, ...).
- Protocol for read-only views handed to strategies and the resolver.
- Strategy callbacks are synchronous and must be fast. Feeds and brokers are async.
- Nothing here calls datetime.now(). Time always comes from a Clock.
Changing a signature in this file is a contract change: update the specification and flag it.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import (
    AsyncIterator,
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import ClassVar, Protocol, TypeVar, runtime_checkable

from trading.core.errors import SafeMessageError
from trading.core.events import (
    BarEvent,
    Event,
    FeatureValue,
    FillEvent,
    OrderIntent,
    OrderUpdate,
    ResolvedOrder,
    TickEvent,
)
from trading.core.models import (
    BrokerInstrument,
    BrokerOrderAck,
    FeedHealth,
    InstrumentRecord,
    InstrumentSnapshot,
    Margin,
    Position,
    ResolutionResult,
    RiskDecision,
    Session,
    StoredBar,
    TradingSession,
    WriteCounts,
)
from trading.core.types import (
    BarDataset,
    BrokerName,
    ExpiryRule,
    InstrumentId,
    Need,
    OptionType,
    SessionState,
    StrategyId,
    Timeframe,
)

E = TypeVar("E", bound=Event)


# --- Secrets ----------------------------------------------------------------------------


class SecretNotFound(SafeMessageError):
    """The named secret is missing or empty. The message carries the name, never a value."""


class SecretsProvider(ABC):
    """Where credentials come from. Values are never logged, cached for display or put in repr."""

    @abstractmethod
    def get(self, name: str) -> str:
        """Return the secret, or raise SecretNotFound."""


# --- Time and calendar ------------------------------------------------------------------


class TimerHandle(ABC):
    """Returned by Clock.call_at."""

    @abstractmethod
    def cancel(self) -> None:
        """Stop the timer from firing. Does nothing if it already fired or was cancelled."""


class Clock(ABC):
    """RealClock in paper and live. SimClock in backtest, advanced only by replayed data."""

    @abstractmethod
    def now(self) -> datetime: ...

    @abstractmethod
    def call_at(
        self, ts: datetime, fn: Callable[[], None], *, critical: bool = False
    ) -> TimerHandle:
        """Run fn at ts. A failing critical timer is a system fault, as on the event bus."""


class Calendar(ABC):
    """Per-exchange sessions, holidays and expiry rules. Rules are data, not code."""

    @abstractmethod
    def is_open(self, exchange: str, ts: datetime) -> bool: ...

    @abstractmethod
    def next_expiry(self, underlying: str, rule: ExpiryRule, ts: datetime) -> date: ...

    @abstractmethod
    def trading_days(self, exchange: str, start: date, end: date) -> Sequence[date]:
        """Days with a session, from start to end, both included."""

    @abstractmethod
    def session(self, exchange: str, day: date) -> TradingSession | None:
        """The day's session, or None if the exchange is closed all day."""

    @abstractmethod
    def previous_trading_day(self, exchange: str, day: date) -> date:
        """The last day with a session strictly before day."""

    @abstractmethod
    def next_trading_day(self, exchange: str, day: date) -> date:
        """The first day with a session strictly after day."""


class EventBus(ABC):
    """In-process, ordered delivery. A failing handler must not stop the bus."""

    @abstractmethod
    def publish(self, event: Event) -> None: ...

    @abstractmethod
    def subscribe(
        self, event_type: type[E], handler: Callable[[E], None], *, critical: bool = False
    ) -> None: ...


# --- Instruments and sessions -----------------------------------------------------------


class InstrumentError(SafeMessageError):
    """The instrument master cannot answer. There is never a default value."""


class InstrumentMaster(ABC):
    """Canonical instruments, broker mappings and chain queries. As-of-date aware.

    Methods that return a value raise InstrumentError when they cannot answer. An index has no
    lot or tick size, so lot_size and tick_size raise for one. from_broker and contract return
    None when nothing matches, and raise if more than one instrument does.
    """

    @abstractmethod
    def to_broker(self, instrument_id: InstrumentId, broker: BrokerName) -> BrokerInstrument: ...

    @abstractmethod
    def from_broker(
        self, broker: BrokerName, token_or_symbol: str, as_of: date
    ) -> InstrumentId | None:
        """The instrument that broker token or symbol meant on that day. Tokens are reused."""

    @abstractmethod
    def lot_size(self, instrument_id: InstrumentId, on: date) -> int: ...

    @abstractmethod
    def tick_size(self, instrument_id: InstrumentId, on: date) -> Decimal: ...

    @abstractmethod
    def expiries(self, underlying: str, on: date) -> Sequence[date]:
        """Option expiries listed on that day, ascending. Futures expiries are not included."""

    @abstractmethod
    def strikes(self, underlying: str, expiry: date, on: date) -> Sequence[Decimal]:
        """Listed strikes in ascending order. Step through this list; never assume a spacing."""

    @abstractmethod
    def contract(
        self, underlying: str, expiry: date, strike: Decimal, opt_type: OptionType
    ) -> InstrumentId | None: ...


class InstrumentStore(ABC):
    """The shared reference database (spec 5.14). Runs only load; the daily refresh saves."""

    @abstractmethod
    def load(self, snapshot_id: str | None, underlyings: Collection[str]) -> InstrumentSnapshot:
        """The records known at that snapshot (None: the latest) for the listed underlyings."""

    @abstractmethod
    def save(self, records: Sequence[InstrumentRecord], taken_at: datetime) -> str:
        """Record what is listed on the day of taken_at and return the new snapshot id.

        Every record has valid_from equal to that day in Asia/Kolkata and valid_to None; the
        store works out validity. All or nothing.
        """


class SessionManager(ABC):
    """Owns login and token lifetime for every broker (spec section 5.18)."""

    @abstractmethod
    def session(self, broker: BrokerName) -> Session:
        """A valid session or raise. Never returns an expired one."""

    @abstractmethod
    def ensure_valid(self, broker: BrokerName) -> None: ...

    @abstractmethod
    def health(self, broker: BrokerName) -> SessionState: ...

    @abstractmethod
    def on_session_renewed(self, callback: Callable[[BrokerName], None]) -> None: ...


# --- Market data transport (decision 48) ------------------------------------------------
# Named data calls only: there is no method, URL, path, header or free message to pass, so a
# caller cannot express an order. Responses are bytes; parsing is the caller's job.


class TransportError(SafeMessageError):
    """A call failed. The message never holds a URL, a header or anything from the response."""


class RequestRefused(TransportError):
    """Not on the allow-list, or over a per-call limit. Nothing was sent."""


class SessionRejected(TransportError):
    """There is no session the broker accepts."""


class RateLimited(TransportError):
    """Too many calls: refused here, or by the broker."""


class QuoteKind(StrEnum):
    FULL = "full"
    OHLC = "ohlc"
    LTP = "ltp"


class CandleInterval(StrEnum):
    MINUTE = "minute"
    MINUTE_3 = "3minute"
    MINUTE_5 = "5minute"
    MINUTE_10 = "10minute"
    MINUTE_15 = "15minute"
    MINUTE_30 = "30minute"
    MINUTE_60 = "60minute"
    DAY = "day"


class StreamMode(StrEnum):
    LTP = "ltp"
    QUOTE = "quote"
    FULL = "full"


class MarketStream(ABC):
    """One streaming connection. It can send subscribe, unsubscribe and mode, nothing else."""

    @abstractmethod
    async def subscribe(self, tokens: Sequence[str]) -> None: ...

    @abstractmethod
    async def unsubscribe(self, tokens: Sequence[str]) -> None: ...

    @abstractmethod
    async def set_mode(self, mode: StreamMode, tokens: Sequence[str]) -> None: ...

    @abstractmethod
    def frames(self) -> AsyncIterator[bytes | str]:
        """What the broker sends, until it closes the stream normally."""

    @abstractmethod
    async def close(self) -> None: ...


class MarketDataTransport(ABC):
    """The only network the market-data path has. It adds the credentials itself."""

    broker: BrokerName

    @abstractmethod
    async def instruments(self, exchange: str | None = None) -> bytes:
        """The instrument dump, as sent. It may be compressed."""

    @abstractmethod
    async def quotes(self, kind: QuoteKind, keys: Sequence[str]) -> bytes:
        """Keys are EXCHANGE:SYMBOL. At most 500 for FULL and 1000 for OHLC and LTP."""

    @abstractmethod
    async def candles(
        self,
        token: str,
        interval: CandleInterval,
        start: datetime,
        end: datetime,
        *,
        continuous: bool = False,
        open_interest: bool = False,
    ) -> bytes: ...

    @abstractmethod
    async def open_stream(self) -> MarketStream: ...


# --- Market data ------------------------------------------------------------------------


class FeedAdapter(ABC):
    """One per broker feed, and ReplayFeed for backtest. Emits canonical-ID events only."""

    name: BrokerName

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def subscribe(self, instruments: Sequence[InstrumentId]) -> None: ...

    @abstractmethod
    async def unsubscribe(self, instruments: Sequence[InstrumentId]) -> None: ...

    @abstractmethod
    def health(self) -> FeedHealth: ...

    @abstractmethod
    def events(self) -> AsyncIterator[TickEvent | BarEvent]: ...

    @abstractmethod
    async def close(self) -> None: ...


@runtime_checkable
class QuoteSource(Protocol):
    """Implemented by the hub. Used by the resolver for PremiumTarget."""

    def mid(self, instrument_id: InstrumentId) -> Decimal | None:
        """Bid/ask midpoint, or None if there is no fresh quote. Never the last traded price."""
        ...


@runtime_checkable
class MarketDataView(QuoteSource, Protocol):
    """Read-only access to the hub for strategies, resolver, risk, portfolio and sim broker."""

    def latest(self, instrument_id: InstrumentId) -> TickEvent | None: ...

    def recent(self, instrument_id: InstrumentId, n: int) -> Sequence[TickEvent]: ...

    def bars(
        self, instrument_id: InstrumentId, timeframe: Timeframe, n: int
    ) -> Sequence[BarEvent]:
        """The last n CLOSED bars, oldest first."""
        ...


@runtime_checkable
class GreeksProvider(Protocol):
    """Implemented by a future Greeks module. Required only for DeltaTarget."""

    def delta(self, instrument_id: InstrumentId) -> Decimal | None: ...


class Journal(ABC):
    """Append-only raw event log used for crash recovery and replay."""

    @abstractmethod
    def append(self, event: Event) -> None: ...

    @abstractmethod
    def flush(self) -> None: ...

    @abstractmethod
    def replay(self, day: date) -> Iterator[Event]: ...


# --- Features ---------------------------------------------------------------------------


class Feature(ABC):
    """A pure indicator. No I/O, no hub access. Incremental update per closed bar.

    Multi-output features return named outputs, for example Supertrend returns
    {'value': ..., 'trend': 1, 'flipped': True}.
    """

    name: ClassVar[str]
    resets_each_session: ClassVar[bool] = False  # True for VWAP-like features

    @property
    def requires(self) -> tuple[str, ...]:
        """Labels of the features this one is built on, such as ("atr(10)",)."""
        return ()

    @abstractmethod
    def warmup(self) -> int:
        """Closed bars needed before outputs are valid.

        Recursive indicators need a multiple of their period.
        """

    @abstractmethod
    def update(
        self, bar: BarEvent, deps: Mapping[str, Mapping[str, FeatureValue]]
    ) -> Mapping[str, FeatureValue]: ...

    @property
    @abstractmethod
    def is_ready(self) -> bool: ...


# --- Strategies -------------------------------------------------------------------------


@runtime_checkable
class PortfolioView(Protocol):
    """Read-only portfolio access, scoped by strategy when strategy_id is given."""

    def position(
        self, instrument_id: InstrumentId, strategy_id: StrategyId | None = None
    ) -> Position | None: ...

    def positions(self, strategy_id: StrategyId | None = None) -> Sequence[Position]: ...

    def day_pnl(self, strategy_id: StrategyId | None = None) -> Decimal: ...


@runtime_checkable
class Context(Protocol):
    """What a strategy may touch. No broker, no file or network access."""

    market: MarketDataView
    portfolio: PortfolioView
    params: Mapping[str, object]
    log: logging.Logger

    def now(self) -> datetime: ...

    def option_type(self, instrument_id: InstrumentId) -> OptionType | None:
        """CE or PE, or None if it is not an option. Raises InstrumentError if unknown."""
        ...


class Strategy(ABC):
    """Plug-in contract. Strategies declare needs and return intents; they never call a broker."""

    id: StrategyId
    needs: Sequence[Need]

    def on_start(self, ctx: Context) -> None:
        return None

    @abstractmethod
    def on_bar(
        self,
        bar: BarEvent,
        features: Mapping[str, Mapping[str, FeatureValue]],
        ctx: Context,
    ) -> Sequence[OrderIntent]:
        """Called when a closed bar arrives and all declared features are ready."""

    def on_tick(self, tick: TickEvent, ctx: Context) -> Sequence[OrderIntent]:
        return ()

    def on_fill(self, fill: FillEvent, ctx: Context) -> None:
        return None

    def on_resume(self, ctx: Context) -> None:
        """After a fault reset, once warm-up gating has re-opened. Re-arm timers here."""
        return None

    def on_stop(self, ctx: Context) -> None:
        return None


# --- Execution --------------------------------------------------------------------------


class ContractResolver(ABC):
    """Intent to one canonical contract, once. Intents carrying an instrument_id bypass it."""

    @abstractmethod
    def resolve(self, intent: OrderIntent, now: datetime) -> ResolutionResult: ...


class RiskEngine(ABC):
    @abstractmethod
    def check(self, order: ResolvedOrder) -> RiskDecision: ...

    @abstractmethod
    def trigger_kill_switch(self, reason: str, triggered_by: str) -> None: ...

    @property
    @abstractmethod
    def killed(self) -> bool: ...


class Broker(ABC):
    """RealBroker adapters and SimulatedBroker share this. Adapters translate IDs last-moment."""

    name: BrokerName

    @abstractmethod
    async def place_order(self, order: ResolvedOrder) -> BrokerOrderAck: ...

    @abstractmethod
    async def modify_order(
        self,
        broker_order_id: str,
        *,
        quantity: int | None = None,
        limit_price: Decimal | None = None,
    ) -> BrokerOrderAck: ...

    @abstractmethod
    async def cancel_order(self, broker_order_id: str) -> BrokerOrderAck: ...

    @abstractmethod
    async def get_orders(self) -> Sequence[OrderUpdate]: ...

    @abstractmethod
    async def get_positions(self) -> Sequence[Position]: ...

    @abstractmethod
    async def get_margin(self) -> Margin: ...

    @abstractmethod
    def updates(self) -> AsyncIterator[OrderUpdate | FillEvent]: ...


class MarketDataStore(ABC):
    """Stored ticks and 1m bars (spec 5.14). Runs only read; the importer and the end-of-day
    compaction write, one at a time.

    A write is atomic: it all happens or nothing changes. A row that cannot be stored exactly is
    refused, never rounded. A write that would leave a partition with fewer rows than it has is
    refused unless `allow_shrink` is given. There is one writer at a time.
    """

    @abstractmethod
    def write_bars(
        self,
        dataset: BarDataset,
        trade_date: date,
        bars: Sequence[StoredBar],
        instruments: Mapping[InstrumentId, InstrumentRecord],
        *,
        allow_shrink: bool = False,
    ) -> WriteCounts:
        """Replaces the partitions (underlying, expiry) that the bars fall in."""

    @abstractmethod
    def write_ticks(
        self,
        trade_date: date,
        ticks: Iterable[TickEvent],
        instruments: Mapping[InstrumentId, InstrumentRecord],
        *,
        allow_shrink: bool = False,
    ) -> WriteCounts:
        """Replaces the partitions (underlying, expiry) that the ticks fall in."""

    @abstractmethod
    def read_bars(
        self,
        dataset: BarDataset,
        trade_date: date,
        instrument_ids: Collection[InstrumentId],
        timeframe: Timeframe,
    ) -> Iterator[StoredBar]:
        """By end time, then instrument id. Empty if nothing is stored."""

    @abstractmethod
    def read_ticks(
        self, trade_date: date, instrument_ids: Collection[InstrumentId]
    ) -> Iterator[TickEvent]:
        """In the order they were written."""

    @abstractmethod
    def trade_dates(self, dataset: BarDataset) -> Sequence[date]:
        """The dates that have stored bars, oldest first."""

    @abstractmethod
    def purge_source(self, source: BrokerName) -> int:
        """Removes every tick and bar that includes the source. Returns the rows removed."""
