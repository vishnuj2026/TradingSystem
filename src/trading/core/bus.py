"""The in-process event bus: one FIFO queue, one dispatch loop (spec section 4.5)."""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NamedTuple

from trading.core.events import Event, SystemAlert
from trading.core.interfaces import E, EventBus
from trading.core.types import Severity

DEFAULT_MAX_DEPTH = 10_000
QUEUE_SOURCE = "event_queue"  # the fault source used when the queue is full

_log = logging.getLogger(__name__)


class QueueFullError(RuntimeError):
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


class InProcessEventBus(EventBus):
    """Single-threaded. publish() only queues; the engine calls dispatch_pending()."""

    def __init__(
        self, on_fault: Callable[[Fault], None], *, max_depth: int = DEFAULT_MAX_DEPTH
    ) -> None:
        if max_depth <= 0:
            raise ValueError("max_depth must be positive")
        self._on_fault = on_fault
        self._max_depth = max_depth
        self._queue: deque[tuple[Event, bool]] = deque()  # (event, is the bus's own alert)
        self._subscriptions: list[_Subscription] = []
        self._by_type: dict[type[Event], tuple[_Subscription, ...]] = {}
        # A list compared with ==, because a bound method of an unhashable object cannot be hashed.
        self._alerted: list[object] = []
        self._dispatching = False
        self._reporting = 0

    def publish(self, event: Event) -> None:
        # Publications made while a fault is being reported skip the limit, so that the
        # fault callback (the kill switch) is never refused.
        if len(self._queue) >= self._max_depth and not self._reporting:
            error = QueueFullError(
                f"event queue is full ({self._max_depth}); {type(event).__name__} refused"
            )
            self._report(QUEUE_SOURCE, error, event.ts, publish_alert=True)
            raise error
        self._queue.append((event, False))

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
            while self._queue:
                event, is_bus_alert = self._queue.popleft()
                for subscription in self._subscriptions_for(type(event)):
                    self._deliver(event, subscription, is_bus_alert)
        finally:
            self._dispatching = False

    def report_critical_failure(self, source: object, error: BaseException, ts: datetime) -> None:
        """Log, raise one alert per source, and call the fault callback. Also used by clocks."""
        self._report(source, error, ts, publish_alert=True)

    def reset_fault(self, source: object) -> None:
        """Allow the next failure of `source` to raise a new alert."""
        if source in self._alerted:
            self._alerted.remove(source)

    def _subscriptions_for(self, event_class: type[Event]) -> tuple[_Subscription, ...]:
        found = self._by_type.get(event_class)
        if found is None:
            found = tuple(
                s for s in self._subscriptions if issubclass(event_class, s.event_type)
            )
            self._by_type[event_class] = found
        return found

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
        _log.critical("%s", message, exc_info=error)
        if publish_alert and source not in self._alerted:
            self._alerted.append(source)
            alert = SystemAlert(
                ts=ts,
                severity=Severity.CRITICAL,
                message=message,
                module=getattr(source, "__module__", __name__),
            )
            self._queue.append((alert, True))
        self._reporting += 1
        try:
            self._on_fault(Fault(source, message, error, ts))
        except Exception:
            _log.critical("fault callback failed while reporting: %s", message, exc_info=True)
        finally:
            self._reporting -= 1


def _name(source: object) -> str:
    if isinstance(source, str):
        return source
    return str(getattr(source, "__qualname__", type(source).__name__))
