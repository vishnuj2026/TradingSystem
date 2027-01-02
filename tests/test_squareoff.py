"""The safety net and the flatten path (card P5-2, built with P5-3). Every value is made up."""

from __future__ import annotations

from datetime import date, time, timedelta

import pytest

from trading.core.events import ResolutionReject
from trading.core.models import TradingSession
from trading.core.types import OrderStatus, Severity, Side
from trading.execution.squareoff import SafetyNet

from .test_oms import Rig
from .test_risk import CE, DAY, LOT, ONE, OTHER, at

AT = time(15, 20)


def session_on(day: date) -> TradingSession | None:
    return TradingSession("NSE", day, at(9, 15), at(15, 30)) if day == DAY else None


def net(rig: Rig) -> SafetyNet:
    safety = SafetyNet(clock=rig.clock, at=AT, session_on=session_on, fire=rig.oms.square_off)
    safety.start()
    return safety


def reach(rig: Rig, hour: int, minute: int, second: int = 0) -> None:
    rig.clock.advance_to(at(hour, minute, second))
    rig.pump()


def test_at_its_time_it_sells_what_is_held() -> None:
    rig = Rig()
    rig.hold(2 * LOT)
    net(rig)
    reach(rig, 15, 19, 59)
    assert rig.broker.placed == []
    reach(rig, 15, 20)
    [order] = rig.broker.placed
    assert (order.instrument_id, order.intent.side, order.quantity) == (CE, Side.SELL, 2 * LOT)
    assert order.intent.instrument_id == CE and order.intent.spec is None


def test_a_short_is_reduced_by_a_buy() -> None:
    rig = Rig()
    rig.hold(-LOT)
    net(rig)
    reach(rig, 15, 20)
    assert [(o.intent.side, o.quantity) for o in rig.broker.placed] == [(Side.BUY, LOT)]


def test_with_a_partly_filled_exit_it_cancels_it_and_sends_only_the_rest() -> None:
    rig = Rig()
    rig.hold(3 * LOT)
    stale = rig.order(Side.SELL, 3, exit_of=True)
    rig.send(stale)
    rig.fill(stale, LOT, "F1")
    net(rig)
    reach(rig, 15, 20)
    assert rig.status(stale) is OrderStatus.CANCELLED
    assert [o.quantity for o in rig.broker.placed] == [3 * LOT, 2 * LOT]


def test_with_an_unconfirmed_cancel_it_waits_and_alerts() -> None:
    rig = Rig()
    rig.hold(LOT)
    stale = rig.order(Side.SELL, exit_of=True)
    rig.send(stale)
    rig.broker.confirms_cancels = False
    net(rig)
    reach(rig, 15, 20)
    assert len(rig.broker.placed) == 1 and rig.alerts() == []
    reach(rig, 15, 21)
    assert len(rig.broker.placed) == 1
    assert len(rig.alerts()) == 1
    rig.oms.on_update(rig.broker.update(stale, OrderStatus.CANCELLED))
    rig.pump()
    assert [o.quantity for o in rig.broker.placed] == [LOT, LOT]


def test_a_refused_cancel_alerts_at_once_and_nothing_is_sent_past_flat() -> None:
    rig = Rig()
    rig.hold(LOT)
    rig.send(rig.order(Side.SELL, exit_of=True))
    rig.broker.refuses_cancels = True
    net(rig)
    reach(rig, 15, 20)
    assert len(rig.broker.placed) == 1
    assert len(rig.alerts()) == 1


def test_a_working_entry_is_cancelled_and_no_entry_follows_that_day() -> None:
    rig = Rig()
    entry = rig.order(instrument=OTHER)
    rig.send(entry)
    net(rig)
    reach(rig, 15, 20)
    assert rig.status(entry) is OrderStatus.CANCELLED
    late = rig.order(instrument=OTHER)
    rig.send(late)
    assert len(rig.broker.placed) == 1
    assert rig.refusals() == ["safety_net"]


def test_a_fill_after_its_time_is_flattened() -> None:
    rig = Rig()
    entry = rig.order()
    rig.send(entry)
    rig.broker.confirms_cancels = False  # the entry fills before its cancel takes
    net(rig)
    reach(rig, 15, 20)
    rig.fill(entry)
    assert [(o.intent.side, o.quantity) for o in rig.broker.placed] == [
        (Side.BUY, LOT), (Side.SELL, LOT)
    ]


def test_with_the_strategy_disabled_the_features_failed_and_no_resolver_it_still_flattens() -> None:
    rig = Rig()
    rig.hold(LOT)
    rig.risk.block_strategy(ONE)
    rig.risk.reduce_only("the feature engine failed")
    exit_order = rig.order(Side.SELL, exit_of=True)
    rig.oms.on_intent(exit_order.intent)
    rig.oms.on_resolution_reject(
        ResolutionReject(
            ts=rig.clock.now(), intent_id=exit_order.intent.intent_id, reason="made up"
        )
    )
    net(rig)
    reach(rig, 15, 20)
    assert [o.quantity for o in rig.broker.placed] == [LOT]


def test_a_rejected_flatten_order_alerts_and_is_not_sent_in_a_loop() -> None:
    rig = Rig()
    rig.hold(LOT)
    rig.broker.refuse = "made-up refusal"
    net(rig)
    reach(rig, 15, 20)
    assert len(rig.broker.placed) == 1
    assert len(rig.alerts()) == 1


def test_a_cancelled_flatten_order_alerts() -> None:
    rig = Rig()
    rig.hold(LOT)
    net(rig)
    reach(rig, 15, 20)
    [order] = rig.broker.placed
    rig.oms.on_update(rig.broker.update(order, OrderStatus.CANCELLED))
    rig.pump()
    assert len(rig.broker.placed) == 1
    assert len(rig.alerts()) == 1


def test_started_after_its_time_on_a_session_day_it_runs_at_once() -> None:
    rig = Rig(now=at(15, 25))
    rig.hold(LOT)
    net(rig)
    reach(rig, 15, 25, 1)
    assert [o.quantity for o in rig.broker.placed] == [LOT]


@pytest.mark.parametrize("days", [1, 2])
def test_a_day_with_no_session_does_nothing_and_it_stays_armed(days: int) -> None:
    rig = Rig()
    net(rig)
    reach(rig, 15, 20)
    rig.hold(LOT)
    rig.clock.advance_to(at(15, 20) + timedelta(days=days))
    rig.pump()
    assert rig.broker.placed == []
    assert rig.alerts(Severity.CRITICAL) == []
