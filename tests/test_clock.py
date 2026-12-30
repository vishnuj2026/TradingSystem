"""Clock tests (task card P0-4)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from zoneinfo import ZoneInfo

import pytest

from trading.core.bus import Fault, InProcessEventBus
from trading.core.clock import RealClock, SimClock
from trading.core.events import SystemAlert
from trading.core.interfaces import Clock
from trading.core.types import Severity

IST = ZoneInfo("Asia/Kolkata")
T0 = datetime(2026, 12, 30, 9, 15, tzinfo=IST)
NAIVE = datetime(2026, 12, 30, 9, 15)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


class Harness:
    """A real bus collecting what a clock reports to it."""

    def __init__(self) -> None:
        self.faults: list[Fault] = []
        self.alerts: list[SystemAlert] = []
        self.bus = InProcessEventBus(self.faults.append)
        self.bus.subscribe(SystemAlert, self.alerts.append, critical=True)


def make_sim() -> tuple[SimClock, Harness]:
    harness = Harness()
    clock = SimClock(T0, harness.bus.report_critical_failure, lambda: harness.bus.faulted, ignore)
    return clock, harness


def appender(trace: list[str], name: str) -> Callable[[], None]:
    return lambda: trace.append(name)


def ignore() -> None:
    """For on_reporter_failed where a test does not care."""


def square_off() -> None:
    raise RuntimeError("square-off broke")


# --- SimClock ---------------------------------------------------------------------------


def test_clocks_require_the_failure_reporter() -> None:
    with pytest.raises(TypeError):
        SimClock(T0)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        RealClock(None)  # type: ignore[call-arg, arg-type]
    with pytest.raises(TypeError):
        SimClock(T0, print)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        RealClock(None, print)  # type: ignore[call-arg, arg-type]
    with pytest.raises(TypeError):
        SimClock(T0, print, bool)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        RealClock(None, print, bool)  # type: ignore[call-arg, arg-type]


def test_timers_fire_by_time_then_registration_order() -> None:
    clock, _ = make_sim()
    trace: list[str] = []
    clock.call_at(at(20), appender(trace, "late"))
    clock.call_at(at(10), appender(trace, "first"))
    clock.call_at(at(10), appender(trace, "second"), critical=True)
    clock.call_at(at(10), appender(trace, "third"))
    clock.advance_to(at(9))
    assert trace == []
    clock.advance_to(at(20))
    assert trace == ["first", "second", "third", "late"]
    clock.advance_to(at(30))
    assert len(trace) == 4  # each timer fires once


def test_now_is_the_due_time_during_a_callback() -> None:
    clock, _ = make_sim()
    seen: list[datetime] = []
    clock.call_at(at(10), lambda: seen.append(clock.now()))
    clock.call_at(at(20), lambda: seen.append(clock.now()))
    clock.advance_to(at(30))
    assert seen == [at(10), at(20)]
    assert clock.now() == at(30)


def test_times_are_in_the_exchange_timezone() -> None:
    harness = Harness()
    start = T0.astimezone(ZoneInfo("UTC"))
    clock = SimClock(start, harness.bus.report_critical_failure, lambda: False, ignore)
    assert clock.now() == T0
    assert clock.now().tzinfo == IST


def test_cancelled_timers_do_not_fire() -> None:
    clock, _ = make_sim()
    trace: list[str] = []
    victim = clock.call_at(at(10), appender(trace, "victim"))
    victim.cancel()
    victim.cancel()  # twice does nothing
    clock.call_at(at(10), lambda: later.cancel())
    later = clock.call_at(at(10), appender(trace, "later"))
    kept = clock.call_at(at(10), appender(trace, "kept"))
    clock.advance_to(at(10))
    assert trace == ["kept"]
    kept.cancel()  # after firing does nothing


def test_a_past_timer_fires_on_the_next_advance_not_inside_call_at() -> None:
    clock, _ = make_sim()
    seen: list[datetime] = []
    clock.advance_to(at(10))
    clock.call_at(at(5), lambda: seen.append(clock.now()))
    assert seen == []
    clock.advance_to(clock.now())
    assert seen == [at(10)]  # the clock does not go back to the due time


def test_a_timer_registered_by_a_callback_for_later_fires_in_the_same_advance() -> None:
    clock, _ = make_sim()
    trace: list[str] = []

    def first() -> None:
        trace.append("first")
        clock.call_at(at(15), appender(trace, "nested"))

    clock.call_at(at(10), first)
    clock.call_at(at(20), appender(trace, "last"))
    clock.advance_to(at(30))
    assert trace == ["first", "nested", "last"]


def test_a_callback_rescheduling_itself_at_now_cannot_loop() -> None:
    clock, _ = make_sim()
    calls: list[datetime] = []

    def again() -> None:
        calls.append(clock.now())
        clock.call_at(clock.now(), again)

    clock.call_at(at(10), again)
    clock.advance_to(at(30))
    assert calls == [at(10)]
    clock.advance_to(clock.now())
    assert calls == [at(10), at(30)]


def test_time_never_goes_backwards() -> None:
    clock, _ = make_sim()
    clock.advance_to(at(10))
    with pytest.raises(ValueError):
        clock.advance_to(at(9))
    assert clock.now() == at(10)


def test_advance_to_cannot_be_called_from_a_callback() -> None:
    clock, harness = make_sim()

    def advance_again() -> None:
        clock.advance_to(at(20))

    clock.call_at(at(10), advance_again, critical=True)
    clock.advance_to(at(10))
    assert isinstance(harness.faults[0].error, RuntimeError)
    assert clock.now() == at(10)


def test_naive_datetimes_are_rejected() -> None:
    clock, harness = make_sim()
    with pytest.raises(ValueError):
        SimClock(NAIVE, harness.bus.report_critical_failure, lambda: False, ignore)
    with pytest.raises(ValueError):
        clock.call_at(NAIVE, lambda: None)
    with pytest.raises(ValueError):
        clock.advance_to(NAIVE)


# --- Failures ---------------------------------------------------------------------------


def test_failing_non_critical_timer_is_logged_and_later_timers_fire(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock, harness = make_sim()
    trace: list[str] = []
    clock.call_at(at(10), square_off)
    clock.call_at(at(10), appender(trace, "same time"))
    clock.call_at(at(20), appender(trace, "later"))
    clock.advance_to(at(20))
    harness.bus.dispatch_pending()
    assert trace == ["same time", "later"]
    assert harness.faults == []
    assert harness.alerts == []
    assert not harness.bus.faulted
    [record] = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert record.levelno == logging.ERROR and record.exc_info


def test_failing_critical_timer_alerts_and_calls_the_fault_callback() -> None:
    clock, harness = make_sim()
    trace: list[str] = []
    clock.call_at(at(10), square_off, critical=True)
    clock.call_at(at(20), appender(trace, "later"), critical=True)
    clock.advance_to(at(60))
    harness.bus.dispatch_pending()

    assert trace == ["later"]
    [alert] = harness.alerts
    assert alert.severity is Severity.CRITICAL
    assert alert.ts == at(10)  # the due time, not the time the clock was advanced to
    assert alert.module == __name__
    assert "square_off" in alert.message
    [fault] = harness.faults
    assert isinstance(fault.error, RuntimeError)
    assert harness.bus.faulted


def test_a_rescheduling_critical_timer_raises_one_alert_until_reset() -> None:
    clock, harness = make_sim()

    def schedule(seconds: int) -> None:
        def fire() -> None:  # a new function object each time, with the same name
            schedule(seconds + 1)
            raise RuntimeError("broken")

        clock.call_at(at(seconds), fire, critical=True)

    schedule(1)
    clock.advance_to(at(3))
    harness.bus.dispatch_pending()
    assert len(harness.faults) == 3
    assert len(harness.alerts) == 1

    harness.bus.reset_fault(harness.faults[0].source)
    assert not harness.bus.faulted
    clock.advance_to(at(4))
    harness.bus.dispatch_pending()
    assert len(harness.alerts) == 2


def test_different_callbacks_raise_their_own_alerts_including_partials() -> None:
    clock, harness = make_sim()

    def fail(name: str) -> None:
        raise RuntimeError(name)

    clock.call_at(at(1), square_off, critical=True)
    clock.call_at(at(1), partial(fail, "risk"), critical=True)
    clock.advance_to(at(1))
    harness.bus.dispatch_pending()
    assert len(harness.alerts) == 2
    assert "fail" in harness.alerts[1].message


def broken_reporter(source: object, error: BaseException, ts: datetime) -> None:
    raise ValueError("reporter broke")


def test_a_failing_reporter_is_logged_and_later_timers_fire(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = SimClock(T0, broken_reporter, lambda: False, ignore)
    trace: list[str] = []
    clock.call_at(at(10), square_off, critical=True)
    clock.call_at(at(10), appender(trace, "same time"), critical=True)
    clock.call_at(at(20), appender(trace, "later"), critical=True)
    clock.advance_to(at(20))
    assert trace == ["same time", "later"]
    [record] = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert record.levelno == logging.CRITICAL and "square_off" in record.getMessage()
    assert record.exc_info and isinstance(record.exc_info[1], ValueError)


# --- Faulted (decision 22) --------------------------------------------------------------


def test_non_critical_timers_are_dropped_while_faulted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock, harness = make_sim()
    trace: list[str] = []
    clock.call_at(at(10), square_off, critical=True)
    clock.call_at(at(10), appender(trace, "strategy, same time"))
    clock.call_at(at(20), appender(trace, "strategy, later"))
    clock.call_at(at(20), appender(trace, "risk"), critical=True)
    clock.advance_to(at(20))
    assert trace == ["risk"]
    dropped = [r for r in caplog.records if "dropped" in r.getMessage()]
    assert [r.levelno for r in dropped] == [logging.CRITICAL, logging.CRITICAL]

    harness.bus.reset_fault(harness.faults[0].source)
    clock.call_at(at(30), appender(trace, "after reset"))
    clock.advance_to(at(30))
    assert trace == ["risk", "after reset"]  # a dropped timer does not come back


def test_after_a_failed_report_non_critical_timers_are_dropped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = SimClock(T0, broken_reporter, lambda: False, ignore)  # nothing else says faulted
    trace: list[str] = []
    assert not clock.reporter_failed
    clock.call_at(at(10), square_off, critical=True)
    clock.call_at(at(10), appender(trace, "strategy, same time"))
    clock.call_at(at(20), appender(trace, "square-off"), critical=True)
    clock.call_at(at(20), appender(trace, "strategy, later"))
    clock.advance_to(at(20))
    clock.call_at(at(30), appender(trace, "strategy, registered after"))
    clock.advance_to(at(30))
    assert trace == ["square-off"]
    assert clock.reporter_failed
    assert len([r for r in caplog.records if "dropped" in r.getMessage()]) == 3
    with pytest.raises(AttributeError):
        clock.reporter_failed = False  # type: ignore[misc]


def test_on_reporter_failed_is_called_once_on_the_first_failure() -> None:
    seen: list[bool] = []
    clock = SimClock(
        T0, broken_reporter, lambda: False, lambda: seen.append(clock.reporter_failed)
    )
    clock.call_at(at(5), square_off)  # non-critical: nothing to report
    clock.advance_to(at(5))
    assert seen == []
    clock.call_at(at(10), square_off, critical=True)
    clock.call_at(at(10), square_off, critical=True)
    clock.call_at(at(20), square_off, critical=True)
    clock.advance_to(at(20))
    assert seen == [True]  # once, with the property already set


def test_a_failing_on_reporter_failed_is_logged_and_later_timers_fire(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken_stop() -> None:
        raise OSError("stop broke")

    clock = SimClock(T0, broken_reporter, lambda: False, broken_stop)
    trace: list[str] = []
    clock.call_at(at(10), square_off, critical=True)
    clock.call_at(at(10), appender(trace, "square-off"), critical=True)
    clock.advance_to(at(10))
    assert trace == ["square-off"]
    assert clock.reporter_failed
    records = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert [r.levelno for r in records] == [logging.CRITICAL, logging.CRITICAL]
    assert records[1].exc_info and isinstance(records[1].exc_info[1], OSError)


# --- next_due ---------------------------------------------------------------------------


def test_next_due_is_the_time_the_next_timer_will_fire() -> None:
    clock, _ = make_sim()
    assert clock.next_due() is None
    first = clock.call_at(at(10), lambda: None)
    clock.call_at(at(20), lambda: None)
    assert clock.next_due() == at(10)
    first.cancel()
    assert clock.next_due() == at(20)
    clock.advance_to(at(20))
    assert clock.next_due() is None
    clock.call_at(at(5), lambda: None)  # already past: it fires at the current time
    assert clock.next_due() == at(20)


# --- RealClock --------------------------------------------------------------------------


async def wait(done: asyncio.Event) -> None:
    await asyncio.wait_for(done.wait(), timeout=2)


def make_real() -> tuple[RealClock, Harness]:
    harness = Harness()
    loop = asyncio.get_running_loop()
    report = harness.bus.report_critical_failure
    clock = RealClock(loop, report, lambda: harness.bus.faulted, ignore)
    return clock, harness


def soon(clock: Clock, milliseconds: int) -> datetime:
    return clock.now() + timedelta(milliseconds=milliseconds)


def test_real_clock_returns_exchange_time() -> None:
    async def run() -> None:
        clock, _ = make_real()
        first = clock.now()
        assert first.tzinfo == IST
        assert clock.now() >= first

    asyncio.run(run())


def test_real_clock_fires_in_time_then_registration_order_and_cancels() -> None:
    async def run() -> None:
        clock, _ = make_real()
        trace: list[str] = []
        done = asyncio.Event()
        due = soon(clock, 30)
        clock.call_at(soon(clock, 60), done.set)
        for n in range(20):
            clock.call_at(due, appender(trace, str(n)))
        clock.call_at(due, appender(trace, "cancelled")).cancel()
        clock.call_at(soon(clock, 10), lambda: trace.append("early"))
        clock.call_at(due, lambda: trace.append("on time" if clock.now() >= due else "too soon"))
        await wait(done)
        assert trace == ["early", *[str(n) for n in range(20)], "on time"]

    asyncio.run(run())


def test_real_clock_past_timer_fires_on_the_loop_not_inside_call_at() -> None:
    async def run() -> None:
        clock, _ = make_real()
        done = asyncio.Event()
        clock.call_at(clock.now() - timedelta(hours=1), done.set)
        assert not done.is_set()
        await wait(done)

    asyncio.run(run())


def test_real_clock_follows_wall_time_not_only_the_loop_delay() -> None:
    class JumpingClock(RealClock):
        max_sleep = 0.01
        offset = timedelta(0)

        def now(self) -> datetime:
            return super().now() + self.offset

    async def run() -> None:
        harness = Harness()
        loop = asyncio.get_running_loop()
        clock = JumpingClock(loop, harness.bus.report_critical_failure, lambda: False, ignore)
        done = asyncio.Event()
        clock.call_at(clock.now() + timedelta(hours=1), done.set)
        await asyncio.sleep(0.02)
        assert not done.is_set()
        clock.offset = timedelta(hours=2)  # the wall clock was corrected, or the machine slept
        await wait(done)

    asyncio.run(run())


def test_real_clock_failures_behave_like_sim_clock() -> None:
    async def run() -> None:
        clock, harness = make_real()
        done = asyncio.Event()
        due = soon(clock, 10)
        clock.call_at(due, square_off, critical=True)
        clock.call_at(due, square_off, critical=True)  # same name: no second alert
        clock.call_at(due, done.set, critical=True)
        await wait(done)
        harness.bus.dispatch_pending()
        assert len(harness.faults) == 2
        assert [a.ts for a in harness.alerts] == [due]

    asyncio.run(run())


def test_real_clock_rejects_naive_datetimes() -> None:
    async def run() -> None:
        clock, _ = make_real()
        with pytest.raises(ValueError):
            clock.call_at(NAIVE, lambda: None)

    asyncio.run(run())


def test_real_clock_drops_non_critical_timers_while_faulted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def run() -> None:
        clock, _ = make_real()
        trace: list[str] = []
        done = asyncio.Event()
        due = soon(clock, 10)
        clock.call_at(due, square_off, critical=True)
        clock.call_at(due, appender(trace, "strategy"))
        clock.call_at(due, appender(trace, "risk"), critical=True)
        clock.call_at(due, done.set, critical=True)
        await wait(done)
        assert trace == ["risk"]

    asyncio.run(run())
    [record] = [r for r in caplog.records if "dropped" in r.getMessage()]
    assert record.levelno == logging.CRITICAL


def test_real_clock_a_failing_reporter_is_logged_and_later_timers_fire(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def run() -> None:
        clock = RealClock(asyncio.get_running_loop(), broken_reporter, lambda: False, ignore)
        done = asyncio.Event()
        due = soon(clock, 10)
        clock.call_at(due, square_off, critical=True)
        clock.call_at(due, done.set, critical=True)
        await wait(done)

    asyncio.run(run())
    [record] = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert record.levelno == logging.CRITICAL and "square_off" in record.getMessage()


def test_real_clock_keeps_unrun_timers_when_a_timer_raises() -> None:
    class Abort(BaseException):
        """Not an Exception, so the timer does not catch it."""

    def abort() -> None:
        raise Abort

    async def run() -> None:
        loop = asyncio.get_running_loop()
        errors: list[object] = []
        loop.set_exception_handler(lambda _, context: errors.append(context.get("exception")))
        clock, _ = make_real()
        trace: list[str] = []
        done = asyncio.Event()
        due = soon(clock, 10)
        clock.call_at(due, abort)
        clock.call_at(due, appender(trace, "second"))
        clock.call_at(due, appender(trace, "third"))
        clock.call_at(due, done.set)
        await wait(done)
        assert trace == ["second", "third"]
        assert [type(e) for e in errors] == [Abort]

    asyncio.run(run())


def test_real_clock_after_a_failed_report_drops_non_critical_timers() -> None:
    async def run() -> None:
        clock = RealClock(asyncio.get_running_loop(), broken_reporter, lambda: False, ignore)
        trace: list[str] = []
        done = asyncio.Event()
        due = soon(clock, 10)
        assert not clock.reporter_failed
        clock.call_at(due, square_off, critical=True)
        clock.call_at(due, appender(trace, "strategy"))
        clock.call_at(due, appender(trace, "square-off"), critical=True)
        clock.call_at(due, done.set, critical=True)
        await wait(done)
        assert trace == ["square-off"]
        assert clock.reporter_failed
        with pytest.raises(AttributeError):
            clock.reporter_failed = False  # type: ignore[misc]

    asyncio.run(run())


def test_real_clock_calls_on_reporter_failed_once() -> None:
    async def run() -> None:
        calls: list[str] = []
        loop = asyncio.get_running_loop()
        clock = RealClock(loop, broken_reporter, lambda: False, lambda: calls.append("stop"))
        done = asyncio.Event()
        due = soon(clock, 10)
        clock.call_at(due, square_off, critical=True)
        clock.call_at(due, square_off, critical=True)
        clock.call_at(due, done.set, critical=True)
        await wait(done)
        assert calls == ["stop"]

    asyncio.run(run())


def test_timers_fired_counts_the_callbacks_that_ran() -> None:
    clock, harness = make_sim()
    assert clock.timers_fired == 0
    clock.call_at(at(1), ignore)
    clock.call_at(at(2), ignore).cancel()
    clock.call_at(at(3), square_off)
    clock.call_at(at(4), square_off, critical=True)  # this failure faults the bus
    clock.call_at(at(5), ignore)  # dropped, so it does not count
    clock.call_at(at(6), ignore, critical=True)
    clock.advance_to(at(10))
    assert harness.bus.faulted
    assert clock.timers_fired == 4
