"""The order manager (spec 5.11, card P5-3): every order from approval to its end.

NEW -> SUBMITTED -> PARTIAL -> FILLED, with CANCELLED and REJECTED as other ends. An illegal
transition is an error. Each state is stored before the next step, so that a restart can reload
what was open. An update that is older than the order's state changes nothing.

A send that fails is tried once more only after the broker's order book shows that the first
attempt is not there, with the same tag.

An exit never goes past flat, counting the exits already working: it is cut to what is left before
the risk engine sees it.

Flattening closes what is held by instrument_id. It first cancels what else is working; an exit
whose cancel is not confirmed still counts as working. A holding whose flatten order was refused or
cancelled is not sent again until flattening is asked for again.

Nothing here awaits inside an event handler: handlers queue what is to be sent or cancelled, and
send_next() does one of them.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, timedelta
from functools import partial
from typing import Protocol

from trading.core.clock import EXCHANGE_TZ
from trading.core.errors import SafeMessageError
from trading.core.events import (
    BarEvent,
    Event,
    FillEvent,
    KillSwitchTriggered,
    OrderIntent,
    OrderUpdate,
    ResolutionReject,
    ResolvedOrder,
    RiskReject,
    SessionStatusChanged,
    SystemAlert,
)
from trading.core.interfaces import Broker, Clock, InstrumentMaster, PortfolioView
from trading.core.models import Rejected
from trading.core.types import (
    BrokerName,
    InstrumentId,
    OrderStatus,
    Severity,
    Side,
    StrategyId,
)
from trading.execution.risk import RiskEngine, WorkingOrder
from trading.execution.router import Router
from trading.execution.squareoff import flatten_order
from trading.storage.sqlite import StoredOrder

_log = logging.getLogger(__name__)

_CANCEL_WAIT = timedelta(seconds=30)  # for the broker to confirm a cancel, before an alert
_KEPT = 10_000  # finished orders and exit intents remembered in memory
_ENTRY, _EXIT, _FLATTEN = "entry", "exit", "flatten"
_ALL = ""  # the flatten scope of the whole account

_S = OrderStatus
LEGAL_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    _S.NEW: frozenset({_S.SUBMITTED, _S.CANCELLED, _S.REJECTED}),
    _S.SUBMITTED: frozenset({_S.PARTIAL, _S.FILLED, _S.CANCELLED, _S.REJECTED}),
    _S.PARTIAL: frozenset({_S.FILLED, _S.CANCELLED}),
    _S.FILLED: frozenset(),
    _S.CANCELLED: frozenset(),
    _S.REJECTED: frozenset(),
}
_RANK = {_S.NEW: 0, _S.SUBMITTED: 1, _S.PARTIAL: 2, _S.FILLED: 3, _S.CANCELLED: 3, _S.REJECTED: 3}


class OrderStateError(SafeMessageError):
    """An order was asked to do what its state does not allow. The message carries states only."""


def check_transition(was: OrderStatus, to: OrderStatus) -> None:
    if to not in LEGAL_TRANSITIONS[was]:
        raise OrderStateError(f"an order cannot go from {was.value} to {to.value}")


def _open(order: StoredOrder) -> bool:
    return bool(LEGAL_TRANSITIONS[order.status])


class OrderStore(Protocol):
    """Where orders are kept. SqliteFillStore is one."""

    def save_order(self, order: StoredOrder) -> None: ...

    def has_order(self, client_tag: str) -> bool: ...

    def add_order_fill(
        self, client_tag: str, broker: BrokerName, fill_id: str, quantity: int
    ) -> bool: ...

    def order_filled(self, client_tag: str) -> int: ...

    def open_orders(self) -> Sequence[StoredOrder]: ...


class MemoryOrderStore:
    """For a run with no database: nothing survives it."""

    def __init__(self) -> None:
        self._orders: dict[str, StoredOrder] = {}
        self._history: deque[tuple[str, OrderStatus]] = deque(maxlen=_KEPT)
        self._fills: dict[tuple[BrokerName, str], tuple[str, int]] = {}
        self._oldest: deque[str] = deque()

    @property
    def history(self) -> list[tuple[str, OrderStatus]]:
        return list(self._history)

    def save_order(self, order: StoredOrder) -> None:
        before = self._orders.get(order.client_tag)
        if before is None:
            self._oldest.append(order.client_tag)
        if before is None or before.status is not order.status:
            self._history.append((order.client_tag, order.status))
        self._orders[order.client_tag] = order
        while len(self._oldest) > _KEPT:
            tag = self._oldest.popleft()
            del self._orders[tag]
            self._fills = {k: v for k, v in self._fills.items() if v[0] != tag}

    def has_order(self, client_tag: str) -> bool:
        return client_tag in self._orders

    def add_order_fill(
        self, client_tag: str, broker: BrokerName, fill_id: str, quantity: int
    ) -> bool:
        if (broker, fill_id) in self._fills:
            return False
        self._fills[broker, fill_id] = (client_tag, quantity)
        return True

    def order_filled(self, client_tag: str) -> int:
        return sum(quantity for tag, quantity in self._fills.values() if tag == client_tag)

    def open_orders(self) -> Sequence[StoredOrder]:
        return tuple(
            o
            for o in self._orders.values()
            if _open(o) or o.filled_qty > self.order_filled(o.client_tag)
        )


class OrderManager:
    """`emit` publishes; `portfolio` must have heard a fill before on_fill() here does."""

    def __init__(
        self,
        *,
        clock: Clock,
        portfolio: PortfolioView,
        master: InstrumentMaster,
        risk: RiskEngine,
        router: Router,
        store: OrderStore,
        emit: Callable[[Event], None],
        flatten_on_kill: bool,
    ) -> None:
        self._clock = clock
        self._portfolio = portfolio
        self._master = master
        self._risk = risk
        self._router = router
        self._store = store
        self._emit = emit
        self._flatten_on_kill = flatten_on_kill
        self._orders: dict[str, StoredOrder] = {}  # by tag
        self._seen: dict[str, int] = {}  # tag -> quantity of its fills
        self._live: dict[str, None] = {}  # tags not final, or with fills still to come; ordered
        self._done: deque[str] = deque()
        self._by_broker_id: dict[str, str] = {}
        self._unsent: dict[str, ResolvedOrder] = {}
        self._requests: deque[tuple[str, str]] = deque()  # ("send" or "cancel", tag)
        self._cancelling: set[str] = set()
        self._exit_intents: deque[str] = deque(maxlen=_KEPT)
        self._scopes: dict[str, date | None] = {}  # what to flatten; a date lapses after it
        self._squared_off: date | None = None  # the day the safety net fired
        self._failed: set[tuple[InstrumentId, StrategyId]] = set()
        self._sequence = 0
        self._closed = False
        self._flattening = False

    # --- what is asked about ----------------------------------------------------------------

    @property
    def pending(self) -> bool:
        """Whether send_next() has something to do."""
        return bool(self._requests)

    def status_of(self, client_tag: str) -> OrderStatus | None:
        order = self._orders.get(client_tag)
        return None if order is None else order.status

    def working(self) -> tuple[WorkingOrder, ...]:
        """What is approved and still to fill."""
        found = []
        for tag in self._live:
            order = self._orders[tag]
            left = self._left(order)
            if left:
                found.append(
                    WorkingOrder(tag, order.instrument_id, order.strategy_id, order.side, left)
                )
        return tuple(found)

    def _left(self, order: StoredOrder) -> int:
        most = order.quantity if _open(order) else order.filled_qty
        return max(0, most - self._seen.get(order.client_tag, 0))

    # --- events -----------------------------------------------------------------------------

    def on_intent(self, intent: OrderIntent) -> None:
        """Only to know which rejected resolutions were exits."""
        if intent.instrument_id is not None:
            self._exit_intents.append(intent.intent_id)

    def on_resolution_reject(self, event: ResolutionReject) -> None:
        if event.intent_id in self._exit_intents:
            self._alert(f"an exit was not resolved, and is not retried: {event.intent_id}")

    def on_resolved(self, order: ResolvedOrder) -> None:
        tag, intent = order.client_tag, order.intent
        if self._closed or tag in self._orders or self._store.has_order(tag):
            return
        if intent.instrument_id is None:
            if self._squared_off == self._today():
                self._emit(
                    RiskReject(
                        ts=self._clock.now(),
                        intent_id=intent.intent_id,
                        check="safety_net",
                        reason="no entry after the safety net's time",
                    )
                )
                return
            self._submit(order, _ENTRY)
            return
        held = self._portfolio.position(order.instrument_id, intent.strategy_id)
        if held is None or held.quantity == 0:
            _log.info("exit of intent %s: nothing is held", intent.intent_id)
            return
        if (held.quantity > 0) == (intent.side is Side.SELL):
            left = abs(held.quantity) - self._working_exits(
                order.instrument_id, intent.strategy_id, intent.side
            )
            if left <= 0:
                _log.info("exit of intent %s: all that is held is working", intent.intent_id)
                return
            if order.quantity > left:
                order = replace(order, quantity=left)
        self._submit(order, _EXIT)  # on the wrong side, the risk engine refuses it

    def on_update(self, update: OrderUpdate) -> None:
        order = self._orders.get(update.client_tag)
        if order is None:
            _log.warning("an update for an order that is not known here")
            return
        self._apply(
            order,
            update.status,
            filled=update.filled_qty,
            broker_order_id=update.order_id,
            reason=update.reason,
        )
        self._flatten_held()

    def on_fill(self, fill: FillEvent) -> None:
        order = self._order_of(fill)
        if order is None:
            self._alert("reconcile: a fill of no known order")
            return
        tag = order.client_tag
        if not self._store.add_order_fill(tag, fill.broker, fill.fill_id, fill.quantity):
            return
        self._seen[tag] = self._seen.get(tag, 0) + fill.quantity
        if _open(order):
            done = self._seen[tag] >= order.quantity
            status = _S.FILLED if done else _S.PARTIAL
            self._apply(order, status, filled=self._seen[tag], broker_order_id=fill.order_id)
        else:
            self._retire(order)
        self.cancel_blocked_entries()
        self._flatten_held()

    def on_bar(self, bar: BarEvent) -> None:
        self.cancel_blocked_entries()

    def on_session(self, event: SessionStatusChanged) -> None:
        self.cancel_blocked_entries()

    def on_kill_switch(self, event: KillSwitchTriggered) -> None:
        self.on_kill()

    # --- the switches -----------------------------------------------------------------------

    def on_kill(self) -> None:
        """Cancel what is open; close what is held only if configured to."""
        for order in self._open_orders():
            if order.purpose != _FLATTEN:
                self._cancel(order)
        if self._flatten_on_kill:
            self.flatten(None, "the kill switch")

    def cancel_blocked_entries(self) -> None:
        for order in self._open_orders():
            if order.purpose == _ENTRY and self._risk.entries_blocked(order.strategy_id):
                self._cancel(order)

    def flatten(self, strategy_id: StrategyId | None, reason: str) -> None:
        """Close what a strategy holds, or the account, and go on until it is closed."""
        _log.critical("flattening %s: %s", strategy_id or "the account", reason)
        self._scopes[strategy_id or _ALL] = None
        self._ask_again(strategy_id)
        self._flatten_held()

    def square_off(self) -> None:
        """The safety net's time: close everything, and take no more entries today."""
        today = self._today()
        self._squared_off = today
        if self._scopes.get(_ALL, today) is not None:
            self._scopes[_ALL] = today
        self._ask_again(None)
        self._flatten_held()

    def close(self) -> None:
        """No more is sent."""
        self._closed = True
        self._requests.clear()

    def _ask_again(self, strategy_id: StrategyId | None) -> None:
        self._failed = {k for k in self._failed if strategy_id not in (None, k[1])}
        self._cancelling.clear()

    def _in_scope(self, strategy_id: StrategyId) -> bool:
        today = self._today()
        return any(
            key in self._scopes and self._scopes[key] in (None, today)
            for key in (_ALL, strategy_id)
        )

    def _flatten_held(self) -> None:
        if self._closed or self._flattening or not self._scopes:
            return
        self._flattening = True
        try:
            for order in self._open_orders():
                if order.purpose != _FLATTEN and self._in_scope(order.strategy_id):
                    self._cancel(order)
            for position in self._portfolio.positions():
                strategy = position.strategy_id
                if strategy is None or not position.quantity or not self._in_scope(strategy):
                    continue
                instrument = position.instrument_id
                if (instrument, strategy) in self._failed:
                    continue
                side = Side.SELL if position.quantity > 0 else Side.BUY
                left = abs(position.quantity) - self._working_exits(instrument, strategy, side)
                if left > 0:
                    self._send_flatten(instrument, strategy, side, left)
        finally:
            self._flattening = False

    def _send_flatten(
        self, instrument: InstrumentId, strategy: StrategyId, side: Side, quantity: int
    ) -> None:
        now = self._clock.now()
        lot = self._master.lot_size(instrument, self._today())
        while True:
            self._sequence += 1
            order = flatten_order(
                instrument_id=instrument,
                strategy_id=strategy,
                side=side,
                quantity=quantity,
                lot_size=lot,
                now=now,
                sequence=self._sequence,
            )
            if not self._store.has_order(order.client_tag):
                break
        self._submit(order, _FLATTEN)

    def _working_exits(self, instrument: InstrumentId, strategy: StrategyId, side: Side) -> int:
        return sum(
            w.quantity
            for w in self.working()
            if w.instrument_id == instrument and w.strategy_id == strategy and w.side is side
        )

    # --- one order --------------------------------------------------------------------------

    def _today(self) -> date:
        return self._clock.now().astimezone(EXCHANGE_TZ).date()

    def _open_orders(self) -> list[StoredOrder]:
        return [o for o in (self._orders[tag] for tag in self._live) if _open(o)]

    def _order_of(self, fill: FillEvent) -> StoredOrder | None:
        tag = self._by_broker_id.get(fill.order_id)
        if tag is not None:
            return self._orders[tag]
        found = [o for o in self._open_orders() if o.intent_id == fill.intent_id]
        return found[0] if len(found) == 1 else None

    def _submit(self, order: ResolvedOrder, purpose: str) -> None:
        intent = order.intent
        decision = self._risk.check(order)
        if isinstance(decision, Rejected):
            if purpose != _ENTRY:
                self._alert(f"an order that closes was refused by {decision.check}")
            if purpose == _FLATTEN:
                self._failed.add((order.instrument_id, intent.strategy_id))
            return
        now = self._clock.now()
        for child in decision.orders:
            stored = StoredOrder(
                client_tag=child.client_tag,
                intent_id=intent.intent_id,
                intent_ts=intent.ts,
                strategy_id=intent.strategy_id,
                broker=self._router.broker_for(child).name,
                instrument_id=child.instrument_id,
                side=intent.side,
                order_type=intent.order_type,
                limit_price=intent.limit_price,
                lots=intent.lots,
                quantity=child.quantity,
                lot_size=child.lot_size,
                purpose=purpose,
                status=_S.NEW,
                filled_qty=0,
                broker_order_id=None,
                reason=None,
                created=now,
                updated=now,
            )
            self._store.save_order(stored)
            self._keep(stored)
            self._unsent[child.client_tag] = child
            self._requests.append(("send", child.client_tag))

    def _keep(self, order: StoredOrder) -> None:
        self._orders[order.client_tag] = order
        if order.broker_order_id is not None:
            self._by_broker_id[order.broker_order_id] = order.client_tag
        self._live[order.client_tag] = None

    def _retire(self, order: StoredOrder) -> None:
        """Forget, in the end, an order that is over and whose fills are all in."""
        tag = order.client_tag
        if _open(order) or self._left(order) or tag not in self._live:
            return
        del self._live[tag]
        self._unsent.pop(tag, None)
        self._cancelling.discard(tag)
        self._done.append(tag)
        while len(self._done) > _KEPT:
            old = self._orders.pop(self._done.popleft())
            self._seen.pop(old.client_tag, None)
            self._by_broker_id.pop(old.broker_order_id or "", None)

    def _apply(
        self,
        order: StoredOrder,
        status: OrderStatus,
        *,
        filled: int = 0,
        broker_order_id: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Move an order on, and store it. What is older than its state changes nothing."""
        was = order.status
        if _RANK[status] < _RANK[was]:
            return
        if was is _S.NEW and status in (_S.PARTIAL, _S.FILLED):
            self._apply(order, _S.SUBMITTED, broker_order_id=broker_order_id)
            order = self._orders[order.client_tag]
            was = order.status
        filled = max(filled, order.filled_qty)
        if status is _S.FILLED and not filled:
            filled = order.quantity
        broker_order_id = order.broker_order_id or broker_order_id
        if status is was:
            if filled == order.filled_qty and broker_order_id == order.broker_order_id:
                return
        else:
            check_transition(was, status)
        updated = replace(
            order,
            status=status,
            filled_qty=filled,
            broker_order_id=broker_order_id,
            reason=reason or order.reason,
            updated=self._clock.now(),
        )
        self._store.save_order(updated)
        self._orders[updated.client_tag] = updated
        if broker_order_id is not None:
            self._by_broker_id[broker_order_id] = updated.client_tag
        if status is not was:
            self._ended(updated)
        self._retire(updated)

    def _ended(self, order: StoredOrder) -> None:
        """Say what the owner has to know about an order that closes and did not."""
        if order.status not in (_S.REJECTED, _S.CANCELLED) or order.purpose == _ENTRY:
            return
        if order.status is _S.CANCELLED:
            asked = order.client_tag in self._cancelling
            if order.purpose != _FLATTEN or asked or self._closed:
                return
        if order.purpose == _FLATTEN:
            self._failed.add((order.instrument_id, order.strategy_id))
        self._alert(
            f"an order that closes was {order.status.value.lower()}: {order.instrument_id}"
        )

    def _cancel(self, order: StoredOrder) -> None:
        tag = order.client_tag
        if order.status is _S.NEW and tag in self._unsent:  # never sent
            self._cancelling.add(tag)
            self._apply(order, _S.CANCELLED, reason="cancelled before it was sent")
        elif tag not in self._cancelling:
            self._cancelling.add(tag)
            self._requests.append(("cancel", tag))

    # --- the broker -------------------------------------------------------------------------

    async def send_next(self) -> None:
        """Send or cancel one order."""
        if not self._requests:
            return
        action, tag = self._requests.popleft()
        order = self._orders.get(tag)
        if order is None or not _open(order):
            return
        if action == "cancel":
            await self._cancel_now(order)
        elif order.status is _S.NEW:
            await self._send(order)
        self._flatten_held()

    async def _send(self, order: StoredOrder) -> None:
        tag = order.client_tag
        resolved = self._unsent.pop(tag, None)
        if resolved is None:
            return
        broker = self._router.broker_for(resolved)
        for _attempt in range(2):
            decision = self._risk.check_send(resolved)
            if isinstance(decision, Rejected):
                self._apply(order, _S.REJECTED, reason=f"refused by {decision.check}")
                return
            try:
                ack = await broker.place_order(resolved)
            except Exception as error:
                _log.warning("placing order %s failed: %s", tag, type(error).__name__)
                book = await self._book(broker)
                if book is None:
                    break  # it may be there: it is not sent again
                if tag in book:
                    found = book[tag]
                    self._apply(
                        order,
                        found.status,
                        filled=found.filled_qty,
                        broker_order_id=found.order_id,
                        reason=found.reason,
                    )
                    return
                continue
            if ack.accepted:
                self._apply(order, _S.SUBMITTED, broker_order_id=ack.broker_order_id)
            else:
                self._apply(order, _S.REJECTED, reason=ack.reason)
            return
        self._apply(order, _S.SUBMITTED, reason="not confirmed by the broker")
        self._alert(f"an order may or may not be at the broker: check tag {tag}")

    async def _book(self, broker: Broker) -> dict[str, OrderUpdate] | None:
        try:
            return {update.client_tag: update for update in await broker.get_orders()}
        except Exception as error:
            _log.warning("the order book cannot be read: %s", type(error).__name__)
            return None

    async def _cancel_now(self, order: StoredOrder) -> None:
        tag = order.client_tag
        accepted = False
        if order.broker_order_id is not None:
            broker = self._router.broker
            try:
                accepted = (await broker.cancel_order(order.broker_order_id)).accepted
            except Exception as error:
                _log.warning("cancelling order %s failed: %s", tag, type(error).__name__)
        if not accepted:
            self._alert(f"an order could not be cancelled and counts as working: tag {tag}")
            return
        self._clock.call_at(
            self._clock.now() + _CANCEL_WAIT, partial(self._still_open, tag), critical=True
        )

    def _still_open(self, tag: str) -> None:
        order = self._orders.get(tag)
        if order is not None and _open(order) and not self._closed:
            self._alert(f"a cancel is not confirmed and the order counts as working: tag {tag}")

    # --- a restart --------------------------------------------------------------------------

    async def restore(self) -> None:
        """After the portfolio's and the risk engine's. The order book is asked first."""
        records = self._store.open_orders()
        book = await self._book(self._router.broker)
        if book is None:
            self._alert("the order book cannot be read at startup: nothing is sent again")
        for record in records:
            self._keep(record)
            self._seen[record.client_tag] = self._store.order_filled(record.client_tag)
            self._recover(record, book)
        for tag, update in (book or {}).items():
            unknown = tag not in self._orders and not self._store.has_order(tag)
            if unknown and LEGAL_TRANSITIONS[update.status]:
                self._alert("reconcile: the broker has an open order that is not known here")
        if self._risk.killed:
            self.on_kill()
        elif self._risk.kept_reduce_only:
            self.flatten(None, self._risk.kept_reduce_only)

    def _recover(self, record: StoredOrder, book: dict[str, OrderUpdate] | None) -> None:
        tag = record.client_tag
        today = record.created.astimezone(EXCHANGE_TZ).date() == self._today()
        found = None if book is None else book.get(tag)
        if found is not None:
            self._apply(
                record,
                found.status,
                filled=found.filled_qty,
                broker_order_id=found.order_id,
                reason=found.reason,
            )
        elif book is not None and record.status is _S.NEW:
            if record.purpose != _ENTRY and today:
                self._unsent[tag] = _resolved_of(record)
                self._requests.append(("send", tag))
            else:
                self._apply(record, _S.CANCELLED, reason="not sent before the restart")
                self._alert("an order was not sent before the restart", Severity.WARNING)
        elif book is not None and _open(record):
            if today:
                self._alert(f"reconcile: an open order is not in the broker's book: tag {tag}")
            else:
                self._apply(record, _S.CANCELLED, reason="a day order of an earlier day")
        order = self._orders[tag]
        if not _open(order) and self._left(order):
            self._alert(f"reconcile: a fill is missing for an order: tag {tag}")

    def _alert(self, message: str, severity: Severity = Severity.CRITICAL) -> None:
        _log.log(
            logging.CRITICAL if severity is Severity.CRITICAL else logging.WARNING, message
        )
        self._emit(
            SystemAlert(
                ts=self._clock.now(), severity=severity, message=message, module=__name__
            )
        )


def _resolved_of(order: StoredOrder) -> ResolvedOrder:
    """An exit or a flatten order as it was stored: it names its instrument, so needs no spec."""
    intent = OrderIntent(
        ts=order.intent_ts,
        intent_id=order.intent_id,
        strategy_id=order.strategy_id,
        side=order.side,
        lots=order.lots,
        order_type=order.order_type,
        limit_price=order.limit_price,
        instrument_id=order.instrument_id,
    )
    return ResolvedOrder(
        ts=order.created,
        intent=intent,
        instrument_id=order.instrument_id,
        quantity=order.quantity,
        lot_size=order.lot_size,
        client_tag=order.client_tag,
    )
