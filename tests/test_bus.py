"""Event bus tests (task card P0-2)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from trading.core.bus import Fault, InProcessEventBus, QueueFullError
from trading.core.events import Event, KillSwitchTriggered, SystemAlert
from trading.core.types import Severity

T0 = datetime(2026, 12, 30, 9, 20, tzinfo=UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class Ping(Event):
    n: int


@dataclass(frozen=True, slots=True, kw_only=True)
class LoudPing(Ping):
    pass


@dataclass(frozen=True, slots=True, kw_only=True)
class Pong(Event):
    n: int


def ping(n: int) -> Ping:
    return Ping(ts=T0 + timedelta(seconds=n), n=n)


def boom(event: Event) -> None:
    raise RuntimeError("boom")


def make_bus(max_depth: int = 1000) -> tuple[InProcessEventBus, list[Fault]]:
    faults: list[Fault] = []
    return InProcessEventBus(faults.append, max_depth=max_depth), faults


def collect_alerts(bus: InProcessEventBus) -> list[SystemAlert]:
    alerts: list[SystemAlert] = []
    bus.subscribe(SystemAlert, alerts.append)
    return alerts


def records_at(caplog: pytest.LogCaptureFixture, level: int) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == level]


# --- Construction and ordering ----------------------------------------------------------


def test_fault_callback_is_required() -> None:
    with pytest.raises(TypeError):
        InProcessEventBus()  # type: ignore[call-arg]


def test_max_depth_must_be_positive() -> None:
    with pytest.raises(ValueError):
        InProcessEventBus(lambda fault: None, max_depth=0)


def test_publish_only_queues() -> None:
    bus, _ = make_bus()
    seen: list[Event] = []
    bus.subscribe(Event, seen.append)
    bus.publish(ping(1))
    assert seen == []
    bus.dispatch_pending()
    assert seen == [ping(1)]


def test_events_are_delivered_fifo_across_types() -> None:
    bus, _ = make_bus()
    seen: list[Event] = []
    bus.subscribe(Ping, seen.append)
    bus.subscribe(Pong, seen.append)
    events: list[Event] = [ping(1), Pong(ts=T0, n=2), ping(3), Pong(ts=T0, n=4)]
    for event in events:
        bus.publish(event)
    bus.dispatch_pending()
    assert seen == events


def test_nested_publish_is_delivered_after_the_current_event() -> None:
    bus, _ = make_bus()
    trace: list[str] = []

    def first(event: Ping) -> None:
        trace.append(f"first:start:{event.n}")
        if event.n == 1:
            bus.publish(ping(3))
            bus.dispatch_pending()  # a nested call does nothing
        trace.append(f"first:end:{event.n}")

    bus.subscribe(Ping, first)
    bus.subscribe(Ping, lambda event: trace.append(f"second:{event.n}"))
    bus.publish(ping(1))
    bus.publish(ping(2))
    bus.dispatch_pending()
    assert trace == [
        "first:start:1", "first:end:1", "second:1",
        "first:start:2", "first:end:2", "second:2",
        "first:start:3", "first:end:3", "second:3",
    ]


def test_subclass_events_reach_base_subscribers_in_subscription_order() -> None:
    bus, _ = make_bus()
    trace: list[str] = []
    bus.subscribe(LoudPing, lambda e: trace.append("loud"))
    bus.subscribe(Event, lambda e: trace.append("event"))
    bus.subscribe(Ping, lambda e: trace.append("ping"))
    bus.publish(LoudPing(ts=T0, n=1))
    bus.dispatch_pending()
    assert trace == ["loud", "event", "ping"]

    trace.clear()
    bus.publish(ping(2))
    bus.dispatch_pending()
    assert trace == ["event", "ping"]


def test_subscription_made_during_dispatch_applies_from_the_next_event() -> None:
    bus, _ = make_bus()
    late: list[int] = []

    def subscribe_late(event: Ping) -> None:
        if event.n == 1:
            bus.subscribe(Ping, lambda e: late.append(e.n))

    bus.subscribe(Ping, subscribe_late)
    bus.publish(ping(1))
    bus.publish(ping(2))
    bus.dispatch_pending()
    assert late == [2]


def test_two_identical_runs_deliver_an_identical_sequence() -> None:
    def run() -> list[tuple[str, str]]:
        bus, _ = make_bus()
        trace: list[tuple[str, str]] = []

        def echo(event: Ping) -> None:
            trace.append(("echo", repr(event)))
            bus.publish(Pong(ts=event.ts, n=event.n))

        bus.subscribe(Ping, echo)
        bus.subscribe(Ping, boom, critical=True)
        bus.subscribe(Event, lambda e: trace.append(("all", repr(e))))
        for n in range(5):
            bus.publish(ping(n))
        bus.dispatch_pending()
        return trace

    assert run() == run()


# --- Non-critical failures --------------------------------------------------------------


def test_non_critical_failure_is_logged_and_others_still_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bus, faults = make_bus()
    alerts = collect_alerts(bus)
    seen: list[int] = []
    bus.subscribe(Ping, boom)
    bus.subscribe(Ping, lambda e: seen.append(e.n))
    bus.publish(ping(1))
    bus.publish(ping(2))
    bus.dispatch_pending()
    assert seen == [1, 2]
    assert faults == []
    assert alerts == []
    errors = records_at(caplog, logging.ERROR)
    assert len(errors) == 2
    assert all(r.exc_info for r in errors)
    assert records_at(caplog, logging.CRITICAL) == []


# --- Critical failures ------------------------------------------------------------------


def test_critical_failure_logs_alerts_and_calls_the_fault_callback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bus, faults = make_bus()
    alerts = collect_alerts(bus)
    seen: list[int] = []
    bus.subscribe(Ping, boom, critical=True)
    bus.subscribe(Ping, lambda e: seen.append(e.n))
    bus.publish(ping(7))
    bus.dispatch_pending()

    assert seen == [7]  # other handlers for the same event still run
    assert len(records_at(caplog, logging.CRITICAL)) == 1
    [alert] = alerts
    assert alert.severity is Severity.CRITICAL
    assert alert.ts == ping(7).ts
    assert alert.module == __name__
    assert "boom" in alert.message and "RuntimeError" in alert.message
    [fault] = faults
    assert fault.source == boom
    assert fault.ts == ping(7).ts
    assert isinstance(fault.error, RuntimeError)


def test_exception_text_is_not_copied_into_the_alert() -> None:
    bus, _ = make_bus()
    alerts = collect_alerts(bus)

    def leaky(event: Ping) -> None:
        raise ValueError("Authorization: token abc123")

    bus.subscribe(Ping, leaky, critical=True)
    bus.publish(ping(1))
    bus.dispatch_pending()
    assert "abc123" not in alerts[0].message


def test_one_alert_per_handler_until_reset(caplog: pytest.LogCaptureFixture) -> None:
    bus, faults = make_bus()
    alerts = collect_alerts(bus)
    bus.subscribe(Ping, boom, critical=True)
    for n in range(3):
        bus.publish(ping(n))
    bus.dispatch_pending()
    assert len(alerts) == 1
    assert len(faults) == 3
    assert len(records_at(caplog, logging.CRITICAL)) == 3

    bus.reset_fault(faults[0].source)
    bus.publish(ping(3))
    bus.publish(ping(4))
    bus.dispatch_pending()
    assert len(alerts) == 2
    assert len(faults) == 5


def test_each_failing_critical_handler_raises_its_own_alert() -> None:
    class Module:
        def on_ping(self, event: Ping) -> None:
            raise RuntimeError("broken")

    bus, faults = make_bus()
    alerts = collect_alerts(bus)
    bus.subscribe(Ping, Module().on_ping, critical=True)
    bus.subscribe(Ping, Module().on_ping, critical=True)
    bus.publish(ping(1))
    bus.publish(ping(2))
    bus.dispatch_pending()
    assert len(alerts) == 2
    assert len(faults) == 4


def test_bound_method_of_an_unhashable_object_can_be_reported() -> None:
    @dataclass
    class Unhashable:
        def on_ping(self, event: Ping) -> None:
            raise RuntimeError("broken")

    bus, faults = make_bus()
    alerts = collect_alerts(bus)
    bus.subscribe(Ping, Unhashable().on_ping, critical=True)
    bus.publish(ping(1))
    bus.dispatch_pending()
    assert len(alerts) == 1
    assert len(faults) == 1


def test_failure_while_handling_the_bus_alert_raises_no_second_alert(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bus, faults = make_bus()
    alerts = collect_alerts(bus)
    bus.subscribe(SystemAlert, boom, critical=True)

    def failing_risk(event: Ping) -> None:
        raise RuntimeError("risk broke")

    bus.subscribe(Ping, failing_risk, critical=True)
    bus.publish(ping(1))
    bus.dispatch_pending()

    assert len(alerts) == 1
    assert [f.source for f in faults] == [failing_risk, boom]
    assert len(records_at(caplog, logging.CRITICAL)) == 2


def test_alert_from_another_publisher_is_not_treated_as_the_bus_alert() -> None:
    bus, faults = make_bus()
    alerts = collect_alerts(bus)
    bus.subscribe(SystemAlert, boom, critical=True)
    bus.publish(SystemAlert(ts=T0, severity=Severity.WARNING, message="x", module="sessions"))
    bus.dispatch_pending()
    assert [a.module for a in alerts] == ["sessions", __name__]
    assert len(faults) == 2  # once on the original, once on the bus's own alert


@pytest.mark.parametrize("critical", [True, False])
def test_fault_callback_that_raises_is_logged_and_dispatch_continues(
    critical: bool, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[Fault] = []

    def bad_callback(fault: Fault) -> None:
        calls.append(fault)
        raise RuntimeError("callback broke")

    bus = InProcessEventBus(bad_callback)
    seen: list[int] = []
    bus.subscribe(Ping, boom, critical=critical)
    bus.subscribe(Ping, lambda e: seen.append(e.n))
    bus.publish(ping(1))
    bus.publish(ping(2))
    bus.dispatch_pending()
    assert seen == [1, 2]
    assert len(calls) == (2 if critical else 0)
    assert any("callback" in r.getMessage() for r in caplog.records) is critical


def test_report_critical_failure_can_be_used_outside_dispatch() -> None:
    bus, faults = make_bus()
    alerts = collect_alerts(bus)

    def square_off() -> None:
        pass

    bus.report_critical_failure(square_off, RuntimeError("late"), T0)
    bus.report_critical_failure(square_off, RuntimeError("late"), T0)
    bus.dispatch_pending()
    assert len(alerts) == 1
    assert len(faults) == 2


# --- Queue depth ------------------------------------------------------------------------


def test_exceeding_max_depth_is_a_fault_and_is_not_silent(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bus, faults = make_bus(max_depth=2)
    seen: list[int] = []
    alerts = collect_alerts(bus)
    bus.subscribe(Ping, lambda e: seen.append(e.n))
    bus.publish(ping(1))
    bus.publish(ping(2))
    for n in (3, 4):
        with pytest.raises(QueueFullError):
            bus.publish(ping(n))

    assert len(faults) == 2
    assert len(records_at(caplog, logging.CRITICAL)) == 2
    bus.dispatch_pending()
    assert seen == [1, 2]  # queued events are kept
    assert len(alerts) == 1
    assert alerts[0].ts == ping(3).ts


def test_fault_callback_can_publish_when_the_queue_is_full() -> None:
    bus: InProcessEventBus
    seen: list[Event] = []

    def trip_kill_switch(fault: Fault) -> None:
        bus.publish(KillSwitchTriggered(ts=fault.ts, reason=fault.message, triggered_by="bus"))

    bus = InProcessEventBus(trip_kill_switch, max_depth=1)
    bus.subscribe(Event, seen.append)
    bus.publish(ping(1))
    with pytest.raises(QueueFullError):
        bus.publish(ping(2))
    bus.dispatch_pending()
    assert [type(e) for e in seen] == [Ping, SystemAlert, KillSwitchTriggered]
    with_room: Callable[[Event], None] = bus.publish
    with_room(ping(3))  # the limit applies again once the fault has been handled
    with pytest.raises(QueueFullError):
        bus.publish(ping(4))


def test_overflow_inside_a_handler_does_not_stop_dispatch() -> None:
    bus, faults = make_bus(max_depth=2)
    seen: list[int] = []

    def flood(event: Ping) -> None:
        for n in range(5):
            bus.publish(Pong(ts=event.ts, n=n))

    bus.subscribe(Ping, flood)
    bus.subscribe(Pong, lambda e: seen.append(e.n))
    bus.publish(ping(1))
    bus.dispatch_pending()
    assert seen == [0, 1]
    assert len(faults) == 1
