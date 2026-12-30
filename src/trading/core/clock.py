"""RealClock and SimClock with cancellable timers (spec section 5.2).

Both clocks order timers by due time, then by registration, and handle a failing callback the
same way. A critical failure goes to `report`, normally InProcessEventBus.report_critical_failure.
While `faulted()` is True, non-critical timers are dropped (decision 22). If `report` itself
raises, the fault was never registered, so the clock drops them from then on (`reporter_failed`)
and calls `on_reporter_failed` once, which the engine uses to stop.
"""

from __future__ import annotations

import asyncio
import heapq
import logging
from collections import deque
from collections.abc import Callable
from datetime import datetime
from functools import partial
from zoneinfo import ZoneInfo

from trading.core.interfaces import Clock, TimerHandle

EXCHANGE_TZ = ZoneInfo("Asia/Kolkata")

# (source, error, due time)
FailureReporter = Callable[[object, BaseException, datetime], None]

_log = logging.getLogger(__name__)


class TimerSource:
    """Names a failing timer callback. Callbacks with the same name are equal.

    A job that re-schedules itself may create a new function each time; comparing names keeps it to
    one alert until reset (decision 18).
    """

    def __init__(self, fn: Callable[[], None]) -> None:
        target: object = fn
        while isinstance(target, partial):
            target = target.func
        self.__module__ = str(getattr(target, "__module__", __name__))
        self.__qualname__ = str(getattr(target, "__qualname__", type(target).__name__))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, TimerSource):
            return NotImplemented
        return (self.__module__, self.__qualname__) == (other.__module__, other.__qualname__)

    def __hash__(self) -> int:
        return hash((self.__module__, self.__qualname__))


class _Timer(TimerHandle):
    def __init__(
        self, due: datetime, order: int, fn: Callable[[], None], critical: bool
    ) -> None:
        self.due = due
        self.order = order
        self.fn = fn
        self.critical = critical
        self.cancelled = False
        self.ran = False  # True once the callback has been called, even if it failed

    def cancel(self) -> None:
        self.cancelled = True

    def __lt__(self, other: _Timer) -> bool:
        return (self.due, self.order) < (other.due, other.order)

    def run(self, report: FailureReporter, faulted: Callable[[], bool]) -> bool:
        """Run the callback. Returns False only if a critical failure could not be reported."""
        if self.cancelled:
            return True
        if not self.critical and faulted():
            _log.critical(
                "timer %s due %s dropped: the system is faulted",
                TimerSource(self.fn).__qualname__,
                self.due.isoformat(),
            )
            return True
        self.ran = True
        try:
            self.fn()
        except Exception as error:
            if self.critical:
                try:
                    report(TimerSource(self.fn), error, self.due)
                except Exception:
                    # The traceback includes the timer's own error as the context.
                    _log.critical(
                        "could not report the failure of critical timer %s due %s",
                        TimerSource(self.fn).__qualname__,
                        self.due.isoformat(),
                        exc_info=True,
                    )
                    return False
            else:
                _log.error(
                    "timer %s due %s failed",
                    TimerSource(self.fn).__qualname__,
                    self.due.isoformat(),
                    exc_info=error,
                )
        return True


class _TimerClock(Clock):
    """How both clocks run a timer, and what they remember about reporting failures."""

    def __init__(
        self,
        report: FailureReporter,
        faulted: Callable[[], bool],
        on_reporter_failed: Callable[[], None],
    ) -> None:
        self._report = report
        self._faulted = faulted
        self._on_reporter_failed = on_reporter_failed
        self._reporter_failed = False

    @property
    def reporter_failed(self) -> bool:
        """True once a critical failure could not be reported. Only a restart clears it."""
        return self._reporter_failed

    def _drop_non_critical(self) -> bool:
        return self._reporter_failed or self._faulted()

    def _run(self, timer: _Timer) -> None:
        if timer.run(self._report, self._drop_non_critical) or self._reporter_failed:
            return
        self._reporter_failed = True
        try:
            self._on_reporter_failed()
        except Exception:
            _log.critical("on_reporter_failed raised: the engine may not stop", exc_info=True)


def _exchange_time(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        raise ValueError("datetimes must be timezone-aware")
    return ts.astimezone(EXCHANGE_TZ)


class SimClock(_TimerClock):
    """Backtest time. It moves only through advance_to(), which the replay feed calls."""

    def __init__(
        self,
        start: datetime,
        report: FailureReporter,
        faulted: Callable[[], bool],
        on_reporter_failed: Callable[[], None],
    ) -> None:
        super().__init__(report, faulted, on_reporter_failed)
        self._now = _exchange_time(start)
        self._timers: list[_Timer] = []  # a heap
        self._deferred: list[_Timer] = []  # registered during an advance and already due
        self._registered = 0
        self._fired = 0
        self._advancing = False

    def now(self) -> datetime:
        return self._now

    @property
    def timers_fired(self) -> int:
        """Callbacks run so far. The replay driver uses it to see that time still moves."""
        return self._fired

    def call_at(
        self, ts: datetime, fn: Callable[[], None], *, critical: bool = False
    ) -> TimerHandle:
        self._registered += 1
        timer = _Timer(_exchange_time(ts), self._registered, fn, critical)
        if self._advancing and timer.due <= self._now:
            self._deferred.append(timer)  # waits for the next advance, so nothing loops for ever
        else:
            heapq.heappush(self._timers, timer)
        return timer

    def next_due(self) -> datetime | None:
        """When the next timer will fire, never before now(). For the replay driver."""
        while self._timers and self._timers[0].cancelled:
            heapq.heappop(self._timers)
        return max(self._timers[0].due, self._now) if self._timers else None

    def advance_to(self, ts: datetime) -> None:
        """Fire every timer due by `ts`, in order, then set the time to `ts`."""
        target = _exchange_time(ts)
        if self._advancing:
            raise RuntimeError("advance_to cannot be called from a timer callback")
        if target < self._now:
            raise ValueError(f"cannot go back from {self._now.isoformat()} to {target.isoformat()}")
        self._advancing = True
        try:
            while self._timers and self._timers[0].due <= target:
                timer = heapq.heappop(self._timers)
                if not timer.cancelled:
                    self._now = max(self._now, timer.due)
                    self._run(timer)
                    self._fired += timer.ran
            self._now = target
        finally:
            self._advancing = False
            for timer in self._deferred:
                heapq.heappush(self._timers, timer)
            self._deferred.clear()


class RealClock(_TimerClock):
    """Paper and live time. The only code allowed to read the system time.

    Timers are kept in one heap with a single loop wake-up, so equal times keep registration order.
    The wake-up is at most `max_sleep` seconds away, so a corrected wall clock or a machine that
    slept does not delay a timer by the full original wait.
    """

    max_sleep = 1.0

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        report: FailureReporter,
        faulted: Callable[[], bool],
        on_reporter_failed: Callable[[], None],
    ) -> None:
        super().__init__(report, faulted, on_reporter_failed)
        self._loop = loop
        self._timers: list[_Timer] = []  # a heap
        self._registered = 0
        self._wake: asyncio.TimerHandle | None = None

    def now(self) -> datetime:
        return datetime.now(EXCHANGE_TZ)

    def call_at(
        self, ts: datetime, fn: Callable[[], None], *, critical: bool = False
    ) -> TimerHandle:
        self._registered += 1
        timer = _Timer(_exchange_time(ts), self._registered, fn, critical)
        heapq.heappush(self._timers, timer)
        self._arm()
        return timer

    def _arm(self) -> None:
        if self._wake is not None:
            self._wake.cancel()
            self._wake = None
        while self._timers and self._timers[0].cancelled:
            heapq.heappop(self._timers)
        if self._timers:
            delay = (self._timers[0].due - self.now()).total_seconds()
            self._wake = self._loop.call_later(min(max(delay, 0.0), self.max_sleep), self._fire)

    def _fire(self) -> None:
        self._wake = None
        now = self.now()
        due: deque[_Timer] = deque()
        # Collected first, so a callback that registers a past time waits for the next wake-up.
        while self._timers and self._timers[0].due <= now:
            due.append(heapq.heappop(self._timers))
        try:
            while due:
                self._run(due.popleft())
        finally:
            for timer in due:  # not run, because an earlier one raised
                heapq.heappush(self._timers, timer)
            self._arm()
