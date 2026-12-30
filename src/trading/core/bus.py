"""The in-process event bus: one FIFO queue, one dispatch loop (spec section 4.5).

Fail-safe: after a critical failure the bus is faulted and delivers to critical subscribers only.
What non-critical subscribers have not received is held until reset_fault() (decision 20).
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NamedTuple

from trading.core.errors import SafeMessageError
from trading.core.events import Event, SystemAlert
from trading.core.interfaces import E, EventBus
from trading.core.types import Severity

DEFAULT_MAX_DEPTH = 10_000
QUEUE_SOURCE = "event_queue"  # the fault source used when the queue is full

_log = logging.getLogger(__name__)


class QueueFullError(SafeMessageError, RuntimeError):
    """publish() refused an event because the queue is at its maximum depth."""


@dataclass(frozen=True, slots=True)
class Fault:
    """What the fault callback receives. Pass `source` to reset_fault() to allow a new alert."""

    source: object  # the failing handler or timer callback, or QUEUE_SOURCE
    message: str
    error: BaseException
    ts: datetime


class _Subscription(NamedTuple):
    event_type: type[Event]
    handler: Callable[[Any], None]
    critical: bool


class _Queued(NamedTuple):
    event: Event
    is_bus_alert: bool
    droppable: bool  # published while faulted, so the held backlog limit applies to it


class InProcessEventBus(EventBus):
    """Single-threaded. publish() only queues; the engine calls dispatch_pending()."""

    def __init__(
        self, on_fault: Callable[[Fault], None], *, max_depth: int = DEFAULT_MAX_DEPTH
    ) -> None:
        if max_depth <= 0:
            raise ValueError("max_depth must be positive")
        self._on_fault = on_fault
        self._max_depth = max_depth
        self._queue: deque[_Queued] = deque()
        # Deliveries owed to non-critical subscribers, oldest first. They precede the queue.
        self._held: deque[tuple[Event, deque[_Subscription]]] = deque()
        self._subscriptions: list[_Subscription] = []
        self._by_type: dict[type[Event], tuple[_Subscription, ...]] = {}
        # A list compared with ==, because a bound method of an unhashable object cannot be hashed.
        self._alerted: list[object] = []
        self._faulted: list[object] = []  # sources not yet reset; non-empty means faulted
        self._discarded = 0
        self._entering_fault = False
        self._dispatching = False
        self._reporting = 0

    @property
    def faulted(self) -> bool:
        return bool(self._faulted)

    @property
    def faulted_sources(self) -> tuple[object, ...]:
        """The sources still to be reset, in the order they failed."""
        return tuple(self._faulted)

    def publish(self, event: Event) -> None:
        # Publications made while a fault is being reported skip the limit, so that the
        # fault callback (the kill switch) is never refused.
        if len(self._queue) >= self._max_depth and not self._reporting:
            error = QueueFullError(
                f"event queue is full ({self._max_depth}); {type(event).__name__} refused"
            )
            self._report(QUEUE_SOURCE, error, event.ts, publish_alert=True)
            raise error
        # What the fault callback publishes as the bus becomes faulted is never discarded.
        droppable = self.faulted and not self._entering_fault
        self._queue.append(_Queued(event, is_bus_alert=False, droppable=droppable))

    def subscribe(
        self, event_type: type[E], handler: Callable[[E], None], *, critical: bool = False
    ) -> None:
        self._subscriptions.append(_Subscription(event_type, handler, critical))
        self._by_type.clear()

    def dispatch_pending(self) -> None:
        """Deliver queued events in order until the queue is empty. A nested call does nothing."""
        if self._dispatching:
            return
        self._dispatching = True
        try:
            while True:
                if self._held and not self._faulted:
                    self._deliver_held()
                elif self._queue:
                    self._deliver_queued(self._queue.popleft())
                else:
                    break
        finally:
            self._dispatching = False

    def report_critical_failure(self, source: object, error: BaseException, ts: datetime) -> None:
        """Log, raise one alert per source, and call the fault callback. Also used by clocks."""
        self._report(source, error, ts, publish_alert=True)

    def reset_fault(self, source: object) -> None:
        """Clear the fault of one source and allow it to raise a new alert.

        The bus leaves the faulted state only when every faulted source has been reset. Held events
        are delivered by the next dispatch_pending().
        """
        if source in self._alerted:
            self._alerted.remove(source)
        if source not in self._faulted:
            return
        self._faulted.remove(source)
        if not self._faulted and self._discarded:
            _log.warning(
                "event bus resumed: %d events were not delivered to non-critical handlers",
                self._discarded,
            )
            self._discarded = 0

    def _subscriptions_for(self, event_class: type[Event]) -> tuple[_Subscription, ...]:
        found = self._by_type.get(event_class)
        if found is None:
            found = tuple(
                s for s in self._subscriptions if issubclass(event_class, s.event_type)
            )
            self._by_type[event_class] = found
        return found

    def _deliver_queued(self, queued: _Queued) -> None:
        event = queued.event
        waiting: deque[_Subscription] = deque()
        for subscription in self._subscriptions_for(type(event)):
            # Checked per handler: a failure stops the non-critical handlers that come after it.
            # Anything already held or waiting goes first, to keep the order.
            if not subscription.critical and (self._faulted or self._held or waiting):
                waiting.append(subscription)
            else:
                self._deliver(event, subscription, queued.is_bus_alert)
        if waiting:
            self._hold(event, waiting, queued.droppable)

    def _hold(self, event: Event, waiting: deque[_Subscription], droppable: bool) -> None:
        if droppable and self._faulted and len(self._held) >= self._max_depth:
            if not self._discarded:
                _log.critical(
                    "held backlog is full (%d): newer events are not delivered to "
                    "non-critical handlers",
                    self._max_depth,
                )
            self._discarded += 1
            return
        self._held.append((event, waiting))

    def _deliver_held(self) -> None:
        event, waiting = self._held[0]
        subscription = waiting.popleft()
        if not waiting:
            self._held.popleft()
        self._deliver(event, subscription, is_bus_alert=False)

    def _deliver(self, event: Event, subscription: _Subscription, is_bus_alert: bool) -> None:
        try:
            subscription.handler(event)
        except Exception as error:
            if subscription.critical:
                # No alert about a failure to handle our own alert: that could loop.
                self._report(
                    subscription.handler, error, event.ts, publish_alert=not is_bus_alert
                )
            else:
                _log.error(
                    "handler %s failed on %s",
                    _name(subscription.handler),
                    type(event).__name__,
                    exc_info=error,
                )

    def _report(
        self, source: object, error: BaseException, ts: datetime, *, publish_alert: bool
    ) -> None:
        # The exception text stays in the log. The alert leaves the machine, so it gets the type.
        message = f"critical failure in {_name(source)}: {type(error).__name__}"
        entering = not self._faulted
        note = "; the event bus is now faulted" if entering else ""
        _log.critical("%s%s", message, note, exc_info=error)
        self._mark_faulted(source)
        if publish_alert and source not in self._alerted:
            self._alerted.append(source)
            alert = SystemAlert(
                ts=ts,
                severity=Severity.CRITICAL,
                message=message,
                module=getattr(source, "__module__", __name__),
            )
            self._queue.append(_Queued(alert, is_bus_alert=True, droppable=False))
        self._reporting += 1
        was_entering = self._entering_fault
        self._entering_fault = entering or was_entering
        try:
            self._on_fault(Fault(source, message, error, ts))
        except Exception:
            _log.critical("fault callback failed while reporting: %s", message, exc_info=True)
            self._mark_faulted(source)  # even if the callback reset it before raising
        finally:
            self._reporting -= 1
            self._entering_fault = was_entering

    def _mark_faulted(self, source: object) -> None:
        if source not in self._faulted:
            self._faulted.append(source)


def _name(source: object) -> str:
    if isinstance(source, str):
        return source
    return str(getattr(source, "__qualname__", type(source).__name__))
