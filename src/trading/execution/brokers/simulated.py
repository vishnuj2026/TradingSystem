"""The simulated broker (spec 5.12, card P5-4, decisions 88, 106, 113 to 115).

Orders are filled from closed 1m bars, as pessimistically as they allow, by the table of card
P5-8. An order fills whole or not at all: there is no volume model.

- The first bar that can fill starts at or after the end of the signal bar (the intent's ts), and
  `fill_delay_bars` minutes later than that. A later change of an order counts from the change.
- MARKET fills at that bar's open, moved against the order by the slippage, then rounded to the
  tick against it. A sell never goes below one tick.
- LIMIT fills when a bar trades through the limit: at the limit, or at the open if that is better.
  No slippage. STOP and STOP_LIMIT are refused.
- An entry that has no fill within `entry_wait_seconds` of the end of the signal bar is
  cancelled. Every order is cancelled at the close of its session, and when the data ends.

Bars say nothing of bid and ask here, so slippage stands for the spread. It is in premium points:
points of the option's price, not of the index.

Margin: a buy that opens or adds to a long needs its premium and costs from the capital. What is
free is the capital, plus what was realised, less the premium held long and what working buys
have reserved. It is checked when the order is placed, not at the fill. A short is not checked:
there is no model of its margin.

The clock, the hub's view and the calendar are passed in; nothing here is random. What happens is
given to `emit`, or without one kept for updates().
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter, deque
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from trading.core.clock import EXCHANGE_TZ
from trading.core.config import SimulatorConfig
from trading.core.events import BarEvent, FillEvent, OrderUpdate, ResolvedOrder
from trading.core.interfaces import (
    Broker,
    Clock,
    InstrumentError,
    InstrumentMaster,
    MarketDataView,
    TimerHandle,
)
from trading.core.models import (
    BrokerOrderAck,
    InstrumentRecord,
    Margin,
    Position,
    TradingSession,
)
from trading.core.types import (
    BrokerName,
    InstrumentId,
    InstrumentKind,
    OptionType,
    OrderStatus,
    OrderType,
    Side,
    Timeframe,
)
from trading.execution.brokers.costs import CostError, CostTable
from trading.execution.tags import is_valid_tag

SIMULATED = BrokerName("simulated")
_MINUTE = Timeframe("1m")
_ONE_MINUTE = timedelta(minutes=1)
_AFTER = timedelta(milliseconds=1)  # a timer runs after what is published at the same moment
_EXCHANGE = "NFO"  # the cost table covers NSE options only
_UPDATES_KEPT = 10_000  # for a caller of updates() that reads late
_ZERO = Decimal(0)

NO_FILL_IN_TIME = "no fill within the entry wait"
AT_CLOSE = "no fill by the close of the session"
DATA_ENDED = "the data ended"

_log = logging.getLogger(__name__)

Event = OrderUpdate | FillEvent
SessionFor = Callable[[InstrumentId, date], TradingSession | None]


def intrinsic_value(opt_type: OptionType, strike: Decimal, spot: Decimal) -> Decimal:
    difference = spot - strike if opt_type is OptionType.CE else strike - spot
    return max(difference, _ZERO)


class _Refused(Exception):
    pass


@dataclass
class _Order:
    order_id: str
    resolved: ResolvedOrder
    quantity: int
    limit: Decimal | None
    tick: Decimal
    earliest: datetime  # a bar that starts before this cannot fill
    deadline: datetime | None  # entries: a bar that starts at or after this cannot fill
    session: TradingSession
    reserved: Decimal = _ZERO
    timers: tuple[TimerHandle, ...] = ()

    @property
    def entry(self) -> bool:
        return self.resolved.intent.spec is not None


@dataclass(frozen=True)
class _Held:
    quantity: int
    avg_price: Decimal
    realised: Decimal


class SimulatedBroker(Broker):
    name = SIMULATED

    def __init__(
        self,
        *,
        clock: Clock,
        market: MarketDataView,
        master: InstrumentMaster,
        records: Iterable[InstrumentRecord],
        session_for: SessionFor,
        settings: SimulatorConfig,
        costs: CostTable,
        report_delay: timedelta,
        emit: Callable[[Event], None] | None = None,
    ) -> None:
        """`report_delay` is how long after its end a bar is published."""
        self._clock = clock
        self._market = market
        self._master = master
        self._records = {r.instrument_id: r for r in records}
        self._session_for = session_for
        self._settings = settings
        self._costs = costs
        self._report_delay = report_delay
        self._emit_to = emit
        self._queue: deque[Event] = deque(maxlen=_UPDATES_KEPT)
        self._waiting: asyncio.Event | None = None
        self._working: dict[str, _Order] = {}  # by order id, in the order placed
        self._today: dict[str, OrderUpdate] = {}  # the latest update of each order of the day
        self._day: date | None = None
        self._held: dict[InstrumentId, _Held] = {}
        self.realised = _ZERO  # net of every fee
        self._skipped: Counter[str] = Counter()  # the reasons are a fixed set

    @property
    def skipped_entries(self) -> Mapping[str, int]:
        """Entries that were refused or cancelled, by reason."""
        return self._skipped

    def restore(self, positions: Sequence[Position], realised: Decimal) -> None:
        """What a restarted run held. Working orders are not restored."""
        for each in positions:
            held = self._held.get(each.instrument_id, _Held(0, _ZERO, _ZERO))
            self._held[each.instrument_id] = _trade(
                held, each.quantity, each.avg_price, _ZERO
            )
        self.realised = realised

    # --- Orders -------------------------------------------------------------------------

    async def place_order(self, order: ResolvedOrder) -> BrokerOrderAck:
        return self.submit(order)

    async def modify_order(
        self,
        broker_order_id: str,
        *,
        quantity: int | None = None,
        limit_price: Decimal | None = None,
    ) -> BrokerOrderAck:
        return self.modify(broker_order_id, quantity=quantity, limit_price=limit_price)

    async def cancel_order(self, broker_order_id: str) -> BrokerOrderAck:
        return self.cancel(broker_order_id)

    def submit(self, order: ResolvedOrder) -> BrokerOrderAck:
        """place_order, for the synchronous pipeline."""
        now = self._clock.now()
        self._roll(now)
        order_id = f"SIM-{order.client_tag}"
        try:
            working = self._accept(order_id, order, now)
        except _Refused as refusal:
            reason = str(refusal)
            if order.intent.spec is not None:
                self._skipped[reason] += 1
            _log.warning("order of intent %s refused: %s", order.intent.intent_id, reason)
            self._update(order_id, order, OrderStatus.REJECTED, reason=reason)
            return BrokerOrderAck(SIMULATED, order.client_tag, accepted=False, reason=reason)
        self._working[order_id] = working
        self._update(order_id, order, OrderStatus.SUBMITTED)
        self._arm(working, now)
        return BrokerOrderAck(SIMULATED, order.client_tag, True, order_id)

    def modify(
        self,
        broker_order_id: str,
        *,
        quantity: int | None = None,
        limit_price: Decimal | None = None,
    ) -> BrokerOrderAck:
        order = self._working.get(broker_order_id)
        if order is None:
            return _no_such_order()
        tag = order.resolved.client_tag
        new_quantity = order.quantity if quantity is None else quantity
        new_limit = order.limit if limit_price is None else limit_price
        try:
            reserved = self._check(order.resolved, new_quantity, new_limit, order)
        except _Refused as refusal:
            return BrokerOrderAck(SIMULATED, tag, False, broker_order_id, str(refusal))
        order.quantity, order.limit, order.reserved = new_quantity, new_limit, reserved
        order.earliest = max(order.earliest, _minute(self._clock.now()))
        return BrokerOrderAck(SIMULATED, tag, True, broker_order_id)

    def cancel(self, broker_order_id: str) -> BrokerOrderAck:
        order = self._working.get(broker_order_id)
        if order is None:
            return _no_such_order()
        self._cancel(order, "cancelled on request")
        return BrokerOrderAck(SIMULATED, order.resolved.client_tag, True, broker_order_id)

    def cancel_contract(self, instrument_id: InstrumentId, reason: str) -> None:
        for order in tuple(self._working.values()):
            if order.resolved.instrument_id == instrument_id:
                self._cancel(order, reason)

    def end_of_data(self) -> None:
        for order in tuple(self._working.values()):
            self._cancel(order, DATA_ENDED)

    def settled(self, instrument_id: InstrumentId, price: Decimal, fees: Decimal) -> None:
        """The contract expired: what is held of it closes at `price`, which may be zero."""
        held = self._held.pop(instrument_id, None)
        if held is not None and held.quantity:
            self.realised += (price - held.avg_price) * held.quantity - fees

    # --- Bars ---------------------------------------------------------------------------

    def on_bar(self, bar: BarEvent) -> None:
        if bar.timeframe != _MINUTE:
            return
        for order in tuple(self._working.values()):
            if order.resolved.instrument_id != bar.instrument_id or not _open_for(order, bar):
                continue
            price = self._fill_price(order, bar)
            if price is not None:
                self._fill(order, price, bar.start_ts)

    def _fill_price(self, order: _Order, bar: BarEvent) -> Decimal | None:
        buy = order.resolved.intent.side is Side.BUY
        if order.limit is None:
            slippage = self._slippage()
            price = bar.open + slippage if buy else bar.open - slippage
            rounding = ROUND_CEILING if buy else ROUND_FLOOR
            ticks = (price / order.tick).to_integral_value(rounding)
            return max(ticks * order.tick, order.tick)
        if buy:
            return min(order.limit, bar.open) if bar.low < order.limit else None
        return max(order.limit, bar.open) if bar.high > order.limit else None

    def _fill(self, order: _Order, price: Decimal, ts: datetime) -> None:
        resolved, intent = order.resolved, order.resolved.intent
        day = ts.astimezone(EXCHANGE_TZ).date()
        fees = self._costs.trade(day, intent.side, price, order.quantity).total
        self._forget(order)
        change = order.quantity if intent.side is Side.BUY else -order.quantity
        held = self._held.get(resolved.instrument_id, _Held(0, _ZERO, _ZERO))
        after = _trade(held, change, price, fees)
        self.realised += after.realised - held.realised
        self._held[resolved.instrument_id] = after
        self._emit(
            FillEvent(
                ts=ts,
                fill_id=f"SIM-F-{resolved.client_tag}",  # one fill an order, the same on a rerun
                order_id=order.order_id,
                intent_id=intent.intent_id,
                strategy_id=intent.strategy_id,
                broker=SIMULATED,
                instrument_id=resolved.instrument_id,
                side=intent.side,
                quantity=order.quantity,
                price=price,
                fees=fees,
            )
        )
        self._update(
            order.order_id,
            resolved,
            OrderStatus.FILLED,
            filled=order.quantity,
            price=price,
            ts=ts,
        )

    # --- What the broker knows ------------------------------------------------------------

    async def get_orders(self) -> Sequence[OrderUpdate]:
        """The latest state of each order of the day."""
        return tuple(self._today.values())

    async def get_positions(self) -> Sequence[Position]:
        return self.positions()

    async def get_margin(self) -> Margin:
        return self.margin()

    def positions(self) -> Sequence[Position]:
        return tuple(
            Position(
                instrument_id=instrument_id,
                broker=SIMULATED,
                strategy_id=None,
                quantity=held.quantity,
                avg_price=held.avg_price,
                realised_pnl=held.realised,
            )
            for instrument_id, held in sorted(self._held.items())
            if held.quantity
        )

    def margin(self) -> Margin:
        long = sum(
            (h.avg_price * h.quantity for h in self._held.values() if h.quantity > 0), _ZERO
        )
        used = long + sum((o.reserved for o in self._working.values()), _ZERO)
        return Margin(available=self._settings.capital + self.realised - used, used=used)

    async def updates(self) -> AsyncIterator[OrderUpdate | FillEvent]:
        """Only without `emit`."""
        self._waiting = asyncio.Event()
        while True:
            while self._queue:
                yield self._queue.popleft()
            self._waiting.clear()
            await self._waiting.wait()

    # --- Checks -------------------------------------------------------------------------

    def _accept(self, order_id: str, order: ResolvedOrder, now: datetime) -> _Order:
        intent = order.intent
        if not is_valid_tag(order.client_tag):
            raise _Refused("the client tag is longer than 20 characters or not A-Z and 0-9")
        if order_id in self._working:
            raise _Refused("an order with this tag is already working")
        if intent.order_type not in (OrderType.MARKET, OrderType.LIMIT):
            raise _Refused("STOP orders are not simulated")
        limit = intent.limit_price if intent.order_type is OrderType.LIMIT else None
        reserved = self._check(order, order.quantity, limit, None)
        day = now.astimezone(EXCHANGE_TZ).date()
        session = self._session_for(order.instrument_id, day)
        if session is None:
            raise _Refused("there is no session today")
        signal_end = intent.ts
        delay = self._settings.fill_delay_bars * _ONE_MINUTE
        deadline = None
        if intent.spec is not None:
            deadline = signal_end + timedelta(seconds=self._settings.entry_wait_seconds)
        return _Order(
            order_id=order_id,
            resolved=order,
            quantity=order.quantity,
            limit=limit,
            tick=self._master.tick_size(order.instrument_id, day),
            earliest=max(signal_end, _minute(now)) + delay,
            deadline=deadline,
            session=session,
            reserved=reserved,
        )

    def _check(
        self, order: ResolvedOrder, quantity: int, limit: Decimal | None, old: _Order | None
    ) -> Decimal:
        """Refuse what the broker would. Returns the capital the order reserves."""
        now = self._clock.now()
        day = now.astimezone(EXCHANGE_TZ).date()
        instrument_id, side = order.instrument_id, order.intent.side
        record = self._records.get(instrument_id)
        if record is None:
            raise _Refused("the instrument is not known")
        if record.kind is not InstrumentKind.OPT or record.exchange != _EXCHANGE:
            raise _Refused("costs are known for NSE options only: not such an option")
        try:
            tick = self._master.tick_size(instrument_id, day)
            self._costs.row(day)
        except InstrumentError:
            raise _Refused("the instrument cannot be traded today") from None
        except CostError:
            raise _Refused("the cost table does not cover today") from None
        if InstrumentKind.OPT not in self._settings.slippage_points:
            raise _Refused("no slippage is configured for options")
        freeze = self._settings.freeze_quantity.get(record.underlying or "")
        if freeze is None:
            raise _Refused("no freeze quantity is configured for the underlying")
        if quantity <= 0 or quantity > freeze:
            raise _Refused("the quantity is not above zero or is over the freeze quantity")
        if limit is not None and (limit <= 0 or limit % tick):
            raise _Refused("the limit price is not a positive multiple of the tick")
        price = self._last_price(instrument_id)
        if price is None:
            raise _Refused("there is no price for the instrument")
        if side is not Side.BUY:
            return _ZERO
        held = self._held.get(instrument_id)
        short = 0 if held is None else max(-held.quantity, 0)
        covering = sum(
            o.quantity
            for o in self._working.values()
            if o is not old
            and o.resolved.instrument_id == instrument_id
            and o.resolved.intent.side is Side.BUY
        )
        opening = max(quantity - max(short - covering, 0), 0)
        if not opening:
            return _ZERO
        cost_price = price + self._slippage() if limit is None else limit
        needed = cost_price * opening + self._costs.trade(day, side, cost_price, opening).total
        free = self.margin().available + (_ZERO if old is None else old.reserved)
        if needed > free:
            raise _Refused("not enough margin")
        return needed

    def _slippage(self) -> Decimal:
        return self._settings.slippage_points[InstrumentKind.OPT]

    def _last_price(self, instrument_id: InstrumentId) -> Decimal | None:
        tick = self._market.latest(instrument_id)
        if tick is not None:
            return tick.price
        bars = self._market.bars(instrument_id, _MINUTE, 1)
        return bars[-1].close if bars else None

    # --- The end of an order ------------------------------------------------------------

    def _arm(self, order: _Order, now: datetime) -> None:
        """The timers that cancel it. One already past cancels it at once."""
        ends = [(order.session.close, AT_CLOSE)]
        if order.deadline is not None:
            ends.append((order.deadline, NO_FILL_IN_TIME))
        for end, reason in ends:
            if order.earliest >= end:
                self._cancel(order, reason)
                return
        timers = []
        for end, reason in ends:
            due = end + self._report_delay + _AFTER
            timers.append(
                self._clock.call_at(due, _canceller(self, order, reason), critical=True)
            )
        order.timers = tuple(timers)

    def expire(self, order: _Order, reason: str) -> None:
        if self._working.get(order.order_id) is order:
            self._cancel(order, reason)

    def _cancel(self, order: _Order, reason: str) -> None:
        self._forget(order)
        if order.entry:
            self._skipped[reason] += 1
        _log.info("order of intent %s cancelled: %s", order.resolved.intent.intent_id, reason)
        self._update(order.order_id, order.resolved, OrderStatus.CANCELLED, reason=reason)

    def _forget(self, order: _Order) -> None:
        del self._working[order.order_id]
        for timer in order.timers:
            timer.cancel()

    def _update(
        self,
        order_id: str,
        order: ResolvedOrder,
        status: OrderStatus,
        *,
        reason: str | None = None,
        filled: int = 0,
        price: Decimal | None = None,
        ts: datetime | None = None,
    ) -> None:
        update = OrderUpdate(
            ts=self._clock.now() if ts is None else ts,
            order_id=order_id,
            intent_id=order.intent.intent_id,
            client_tag=order.client_tag,
            broker=SIMULATED,
            instrument_id=order.instrument_id,
            status=status,
            filled_qty=filled,
            avg_price=price,
            reason=reason,
        )
        self._today[order_id] = update
        self._emit(update)

    def _emit(self, event: Event) -> None:
        if self._emit_to is not None:
            self._emit_to(event)
            return
        self._queue.append(event)
        if self._waiting is not None:
            self._waiting.set()

    def _roll(self, now: datetime) -> None:
        day = now.astimezone(EXCHANGE_TZ).date()
        if day != self._day:
            self._day = day
            self._today = {k: v for k, v in self._today.items() if k in self._working}


def _canceller(broker: SimulatedBroker, order: _Order, reason: str) -> Callable[[], None]:
    return lambda: broker.expire(order, reason)


def _open_for(order: _Order, bar: BarEvent) -> bool:
    start = bar.start_ts
    return (
        order.earliest <= start < order.session.close
        and start.astimezone(EXCHANGE_TZ).date() == order.session.day
        and (order.deadline is None or start < order.deadline)
    )


def _minute(ts: datetime) -> datetime:
    return ts.replace(second=0, microsecond=0)


def _trade(held: _Held, change: int, price: Decimal, fees: Decimal) -> _Held:
    """Average cost, signed units, fees taken at once. As portfolio.positions, which execution
    may not import.
    """
    quantity = held.quantity + change
    closed = min(abs(held.quantity), abs(change)) if held.quantity * change < 0 else 0
    result = (price - held.avg_price) * closed * (1 if held.quantity > 0 else -1) - fees
    average = held.avg_price
    if held.quantity * change >= 0:
        average = (average * abs(held.quantity) + price * abs(change)) / abs(quantity)
    elif quantity * held.quantity < 0:
        average = price
    elif quantity == 0:
        average = _ZERO
    return _Held(quantity, average, held.realised + result)


def _no_such_order() -> BrokerOrderAck:
    return BrokerOrderAck(SIMULATED, "", accepted=False, reason="no such working order")
