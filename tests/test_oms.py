"""The order manager (task card P5-3). Every price, quantity and limit is made up."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Coroutine, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import product
from pathlib import Path
from typing import Any

import pytest

from trading.core.clock import SimClock
from trading.core.config import RiskConfig
from trading.core.events import (
    Event,
    FillEvent,
    OrderIntent,
    OrderUpdate,
    ResolutionReject,
    ResolvedOrder,
    RiskReject,
    SystemAlert,
)
from trading.core.interfaces import Broker
from trading.core.models import BrokerOrderAck, Margin, Position, TradingSession
from trading.core.types import (
    AtmOffset,
    BrokerName,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    Mode,
    OptionType,
    OrderStatus,
    OrderType,
    Severity,
    Side,
    StrategyId,
)
from trading.execution.killswitch import MemoryRiskState
from trading.execution.oms import (
    LEGAL_TRANSITIONS,
    MemoryOrderStore,
    OrderManager,
    OrderStateError,
    check_transition,
)
from trading.execution.risk import RiskEngine
from trading.execution.router import Router
from trading.execution.tags import order_tag
from trading.instruments.master import SnapshotInstrumentMaster
from trading.storage.sqlite import SqliteFillStore

from .test_risk import CE, LOT, ONE, OTHER, SNAPSHOT, TWO, Holdings, Market, at

D = Decimal
NAME = BrokerName("simulated")


def run(work: Coroutine[Any, Any, None]) -> None:
    asyncio.run(work)


class FakeBroker(Broker):
    """A book kept by tag. `fail` makes the next placements raise, before or after reaching it."""

    name = NAME

    def __init__(self, clock: SimClock) -> None:
        self.clock = clock
        self.placed: list[ResolvedOrder] = []
        self.cancelled: list[str] = []
        self.book: dict[str, OrderUpdate] = {}  # by tag
        self.fail: list[str] = []  # "lost" or "arrived", one per placement
        self.refuse = ""
        self.confirms_cancels = True
        self.refuses_cancels = False
        self.calls: list[str] = []
        self.emitted: list[OrderUpdate] = []

    def update(
        self, order: ResolvedOrder, status: OrderStatus, filled: int = 0, reason: str | None = None
    ) -> OrderUpdate:
        update = OrderUpdate(
            ts=self.clock.now(), order_id=f"B-{order.client_tag}",
            intent_id=order.intent.intent_id, client_tag=order.client_tag, broker=NAME,
            instrument_id=order.instrument_id, status=status, filled_qty=filled, reason=reason,
        )
        self.book[order.client_tag] = update
        return update

    async def place_order(self, order: ResolvedOrder) -> BrokerOrderAck:
        self.calls.append("place")
        self.placed.append(order)
        failure = self.fail.pop(0) if self.fail else ""
        if failure == "lost":
            raise TimeoutError
        if self.refuse:
            return BrokerOrderAck(NAME, order.client_tag, False, reason=self.refuse)
        self.update(order, OrderStatus.SUBMITTED)
        if failure == "arrived":
            raise TimeoutError
        return BrokerOrderAck(NAME, order.client_tag, True, f"B-{order.client_tag}")

    async def modify_order(
        self, broker_order_id: str, *, quantity: int | None = None,
        limit_price: Decimal | None = None,
    ) -> BrokerOrderAck:
        raise NotImplementedError

    async def cancel_order(self, broker_order_id: str) -> BrokerOrderAck:
        self.calls.append("cancel")
        self.cancelled.append(broker_order_id)
        tag = broker_order_id.removeprefix("B-")
        if self.refuses_cancels:
            return BrokerOrderAck(NAME, tag, False, broker_order_id, "made-up refusal")
        if self.confirms_cancels:
            [order] = [o for o in self.placed if o.client_tag == tag][-1:]
            self.emitted.append(self.update(order, OrderStatus.CANCELLED))
        return BrokerOrderAck(NAME, tag, True, broker_order_id)

    async def get_orders(self) -> Sequence[OrderUpdate]:
        self.calls.append("book")
        return tuple(self.book.values())

    async def get_positions(self) -> Sequence[Position]:
        return ()

    async def get_margin(self) -> Margin:
        return Margin(D(0), D(0))

    def updates(self) -> AsyncIterator[OrderUpdate | FillEvent]:
        raise NotImplementedError


class Rig:
    def __init__(
        self,
        *,
        store: Any = None,
        state: Any = None,
        broker: FakeBroker | None = None,
        portfolio: Holdings | None = None,
        now: datetime | None = None,
        flatten_on_kill: bool = False,
        **limits: Any,
    ) -> None:
        self.clock = SimClock(now or at(10, 0, 30), lambda *_: None, lambda: False, lambda: None)
        self.market = Market()
        self.portfolio = portfolio or Holdings()
        self.events: list[Event] = []
        master = SnapshotInstrumentMaster(SNAPSHOT)
        self.risk = RiskEngine(
            clock=self.clock,
            market=self.market,  # type: ignore[arg-type]
            portfolio=self.portfolio,
            master=master,
            underlying_of=lambda _instrument: "NIFTY",
            session_for=lambda _i, day: TradingSession("NSE", day, at(9, 15), at(15, 30)),
            settings=RiskConfig.model_validate({"daily_loss_action": "lockout_day", **limits}),
            state=state or MemoryRiskState(),
            emit=self.events.append,
            working=lambda: self.oms.working(),
        )
        self.risk.restore()
        self.broker = broker or FakeBroker(self.clock)
        self.broker.clock = self.clock
        self.store = store or MemoryOrderStore()
        self.oms = OrderManager(
            clock=self.clock,
            portfolio=self.portfolio,
            master=master,
            risk=self.risk,
            router=Router((self.broker,)),
            store=self.store,
            emit=self.events.append,
            flatten_on_kill=flatten_on_kill,
        )
        self._count = 0

    # --- made-up input ------------------------------------------------------------------

    def order(
        self,
        side: Side = Side.BUY,
        lots: int = 1,
        *,
        exit_of: bool = False,
        instrument: InstrumentId = CE,
        strategy: StrategyId = ONE,
        name: str = "",
    ) -> ResolvedOrder:
        self._count += 1
        intent_id = name or f"intent-{self._count}"
        spec = None if exit_of else InstrumentSpec(
            underlying="NIFTY", kind=InstrumentKind.OPT, opt_type=OptionType.CE,
            expiry_rule="weekly_nearest", strike_rule=AtmOffset(0),
        )
        intent = OrderIntent(
            ts=self.clock.now(), intent_id=intent_id, strategy_id=strategy, side=side, lots=lots,
            order_type=OrderType.MARKET, spec=spec,
            instrument_id=instrument if exit_of else None,
        )
        return ResolvedOrder(
            ts=self.clock.now(), intent=intent, instrument_id=instrument, quantity=lots * LOT,
            lot_size=LOT, client_tag=order_tag(intent_id),
        )

    def send(self, *orders: ResolvedOrder) -> None:
        for order in orders:
            self.oms.on_resolved(order)
        self.pump()

    def pump(self) -> None:
        async def all_of_it() -> None:
            while self.oms.pending or self.broker.emitted:
                while self.oms.pending:
                    await self.oms.send_next()
                while self.broker.emitted:
                    self.oms.on_update(self.broker.emitted.pop(0))

        run(all_of_it())

    def fill(
        self, order: ResolvedOrder, quantity: int | None = None, fill_id: str = ""
    ) -> FillEvent:
        """The portfolio hears it first, then the order manager."""
        quantity = order.quantity if quantity is None else quantity
        intent = order.intent
        key = (order.instrument_id, intent.strategy_id)
        change = quantity if intent.side is Side.BUY else -quantity
        self.portfolio.held[key] = self.portfolio.held.get(key, 0) + change
        fill = FillEvent(
            ts=self.clock.now(), fill_id=fill_id or f"F-{order.client_tag}",
            order_id=f"B-{order.client_tag}", intent_id=intent.intent_id,
            strategy_id=intent.strategy_id, broker=NAME, instrument_id=order.instrument_id,
            side=intent.side, quantity=quantity, price=D(100),
        )
        self.risk.on_fill(fill)
        self.oms.on_fill(fill)
        self.pump()
        return fill

    def hold(
        self, quantity: int, instrument: InstrumentId = CE, strategy: StrategyId = ONE
    ) -> None:
        self.portfolio.held[(instrument, strategy)] = quantity

    def status(self, order: ResolvedOrder) -> OrderStatus:
        found = self.oms.status_of(order.client_tag)
        assert found is not None
        return found

    def alerts(self, severity: Severity = Severity.CRITICAL) -> list[str]:
        return [
            e.message for e in self.events
            if isinstance(e, SystemAlert) and e.severity is severity
        ]

    def refusals(self) -> list[str]:
        return [e.check for e in self.events if isinstance(e, RiskReject)]


# --- the states ----------------------------------------------------------------------------

S, P, F, C, R, N = (
    OrderStatus.SUBMITTED, OrderStatus.PARTIAL, OrderStatus.FILLED, OrderStatus.CANCELLED,
    OrderStatus.REJECTED, OrderStatus.NEW,
)
LEGAL = {(N, S), (N, C), (N, R), (S, P), (S, F), (S, C), (S, R), (P, F), (P, C)}


def test_the_legal_transitions_are_those_listed() -> None:
    assert {(a, b) for a, to in LEGAL_TRANSITIONS.items() for b in to} == LEGAL


@pytest.mark.parametrize(("was", "to"), list(product(OrderStatus, OrderStatus)))
def test_every_other_transition_is_an_error(was: OrderStatus, to: OrderStatus) -> None:
    if (was, to) in LEGAL:
        check_transition(was, to)
    else:
        with pytest.raises(OrderStateError):
            check_transition(was, to)


def test_an_order_is_stored_before_it_is_sent_and_at_every_step() -> None:
    rig = Rig()
    order = rig.order()
    rig.oms.on_resolved(order)
    assert rig.status(order) is N and rig.broker.placed == []
    assert [status for _, status in rig.store.history] == [N]
    rig.pump()
    rig.fill(order)
    assert [status for _, status in rig.store.history] == [N, S, F]
    assert rig.oms.working() == ()


def test_a_partial_fill_then_the_rest() -> None:
    rig = Rig()
    order = rig.order(lots=2)
    rig.send(order)
    rig.fill(order, LOT, "F1")
    assert rig.status(order) is P
    assert [w.quantity for w in rig.oms.working()] == [LOT]
    rig.fill(order, LOT, "F2")
    assert rig.status(order) is F
    assert rig.oms.working() == ()


def test_a_duplicate_update_or_fill_changes_nothing() -> None:
    rig = Rig()
    order = rig.order(lots=2)
    rig.send(order)
    rig.fill(order, LOT, "F1")
    before = list(rig.store.history)
    rig.oms.on_update(rig.broker.update(order, S))  # stale
    rig.oms.on_update(rig.broker.update(order, P, LOT))
    rig.oms.on_update(rig.broker.update(order, P, LOT))
    rig.oms.on_fill(
        FillEvent(
            ts=rig.clock.now(), fill_id="F1", order_id=f"B-{order.client_tag}",
            intent_id=order.intent.intent_id, strategy_id=ONE, broker=NAME, instrument_id=CE,
            side=Side.BUY, quantity=LOT, price=D(100),
        )
    )
    assert rig.store.history == before
    assert [w.quantity for w in rig.oms.working()] == [LOT]
    rig.send(order)  # the same resolved order again
    assert len(rig.broker.placed) == 1


def test_an_update_that_contradicts_a_finished_order_is_an_error() -> None:
    rig = Rig()
    order = rig.order()
    rig.send(order)
    rig.fill(order)
    with pytest.raises(OrderStateError):
        rig.oms.on_update(rig.broker.update(order, C))


def test_a_filled_update_before_its_fill_still_counts_as_working() -> None:
    rig = Rig()
    rig.hold(LOT)
    first = rig.order(Side.SELL, exit_of=True)
    rig.send(first)
    rig.oms.on_update(rig.broker.update(first, F, LOT))
    assert [w.quantity for w in rig.oms.working()] == [LOT]
    rig.send(rig.order(Side.SELL, exit_of=True))
    assert len(rig.broker.placed) == 1  # nothing was sent past flat


# --- exits ---------------------------------------------------------------------------------


def test_an_exit_larger_than_the_holding_is_clipped_to_it() -> None:
    rig = Rig()
    rig.hold(LOT)
    order = rig.order(Side.SELL, 2, exit_of=True)
    rig.send(order)
    assert [o.quantity for o in rig.broker.placed] == [LOT]
    assert rig.refusals() == []  # the risk engine saw the clipped order


def test_an_exit_with_the_holding_already_working_sends_nothing() -> None:
    rig = Rig()
    rig.hold(LOT)
    rig.send(rig.order(Side.SELL, 2, exit_of=True))
    rig.send(rig.order(Side.SELL, 2, exit_of=True))
    assert len(rig.broker.placed) == 1
    assert rig.refusals() == []


def test_an_exit_clipped_to_part_of_a_lot_sends_the_units_held() -> None:
    rig = Rig()
    rig.hold(40)
    rig.send(rig.order(Side.SELL, exit_of=True))
    assert [o.quantity for o in rig.broker.placed] == [40]


def test_an_exit_of_nothing_held_sends_nothing() -> None:
    rig = Rig()
    rig.send(rig.order(Side.SELL, exit_of=True))
    assert rig.broker.placed == []


def test_a_rejected_exit_alerts_and_the_next_one_goes() -> None:
    rig = Rig()
    rig.hold(LOT)
    rig.broker.refuse = "made-up refusal"
    first = rig.order(Side.SELL, exit_of=True)
    rig.send(first)
    assert rig.status(first) is R
    assert len(rig.alerts()) == 1
    rig.broker.refuse = ""
    rig.send(rig.order(Side.SELL, exit_of=True))
    assert len(rig.broker.placed) == 2


def test_a_rejected_entry_does_not_alert() -> None:
    rig = Rig()
    rig.broker.refuse = "made-up refusal"
    order = rig.order()
    rig.send(order)
    assert rig.status(order) is R
    assert rig.alerts() == []


def test_an_exit_that_does_not_resolve_alerts_and_an_entry_does_not() -> None:
    rig = Rig()
    exit_order, entry = rig.order(Side.SELL, exit_of=True), rig.order()
    for order in (exit_order, entry):
        rig.oms.on_intent(order.intent)
    rig.oms.on_resolution_reject(
        ResolutionReject(ts=rig.clock.now(), intent_id=entry.intent.intent_id, reason="made up")
    )
    assert rig.alerts() == []
    rig.oms.on_resolution_reject(
        ResolutionReject(
            ts=rig.clock.now(), intent_id=exit_order.intent.intent_id, reason="made up"
        )
    )
    assert len(rig.alerts()) == 1


# --- retries and restarts ------------------------------------------------------------------


def test_a_timeout_with_the_order_in_the_book_is_not_sent_again() -> None:
    rig = Rig()
    rig.broker.fail = ["arrived"]
    order = rig.order()
    rig.send(order)
    assert rig.broker.calls == ["place", "book"]
    assert rig.status(order) is S


def test_a_timeout_without_the_order_in_the_book_sends_it_once_more_with_the_same_tag() -> None:
    rig = Rig()
    rig.broker.fail = ["lost"]
    order = rig.order()
    rig.send(order)
    assert rig.broker.calls == ["place", "book", "place"]
    assert [o.client_tag for o in rig.broker.placed] == [order.client_tag] * 2
    assert rig.status(order) is S


def test_two_timeouts_are_not_retried_again_and_the_order_counts_as_working() -> None:
    rig = Rig()
    rig.broker.fail = ["lost", "lost", "lost"]
    order = rig.order()
    rig.send(order)
    assert rig.broker.calls == ["place", "book", "place", "book"]
    assert [w.client_tag for w in rig.oms.working()] == [order.client_tag]
    assert len(rig.alerts()) == 1


def stores(path: Path) -> SqliteFillStore:
    return SqliteFillStore(path, Mode.PAPER, "r", per_run=False)


def test_a_restart_finds_its_order_in_the_book_and_does_not_send_it_again(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    first = Rig(store=stores(path), state=stores(path))
    order = first.order()
    first.send(order)
    again = Rig(store=stores(path), state=stores(path), broker=first.broker)
    run(again.oms.restore())
    again.pump()
    assert len(first.broker.placed) == 1
    assert again.status(order) is S
    assert [w.quantity for w in again.oms.working()] == [LOT]
    again.fill(order)
    assert again.status(order) is F


def test_a_restart_with_an_unsent_exit_sends_it_once(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    first = Rig(store=stores(path), state=stores(path))
    first.hold(LOT)
    order = first.order(Side.SELL, exit_of=True)
    first.oms.on_resolved(order)  # stored, and the process dies before it is sent
    again = Rig(store=stores(path), state=stores(path), portfolio=first.portfolio)
    run(again.oms.restore())
    again.pump()
    assert again.broker.calls[0] == "book"
    assert [o.client_tag for o in again.broker.placed] == [order.client_tag]
    assert again.status(order) is S


def test_a_restart_with_an_unsent_entry_does_not_send_a_stale_signal(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    first = Rig(store=stores(path), state=stores(path))
    order = first.order()
    first.oms.on_resolved(order)
    again = Rig(store=stores(path), state=stores(path))
    run(again.oms.restore())
    again.pump()
    assert again.broker.placed == []
    assert again.status(order) is C
    assert len(again.alerts(Severity.WARNING)) == 1


def test_a_restart_does_not_resend_an_order_the_book_has_lost(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    first = Rig(store=stores(path), state=stores(path))
    order = first.order()
    first.send(order)
    again = Rig(store=stores(path), state=stores(path))  # a broker with an empty book
    run(again.oms.restore())
    again.pump()
    assert again.broker.placed == []
    assert len(again.alerts()) == 1
    assert [w.client_tag for w in again.oms.working()] == [order.client_tag]


def test_a_restart_says_that_a_fill_was_missed(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    first = Rig(store=stores(path), state=stores(path))
    order = first.order()
    first.send(order)
    first.broker.update(order, F, LOT)
    again = Rig(store=stores(path), state=stores(path), broker=first.broker)
    run(again.oms.restore())
    assert again.status(order) is F
    assert any("fill" in message for message in again.alerts())
    assert [w.quantity for w in again.oms.working()] == [LOT]


# --- reduce only, the kill switch and blocked entries --------------------------------------


def test_reduce_only_refuses_a_queued_entry_and_passes_a_flatten() -> None:
    rig = Rig()
    rig.hold(LOT)
    entry = rig.order(instrument=OTHER)
    rig.oms.on_resolved(entry)  # queued
    rig.risk.reduce_only("the feature engine failed")
    rig.oms.flatten(None, "the feature engine failed")
    rig.pump()
    assert rig.status(entry) in (C, R)
    assert [(o.instrument_id, o.intent.side, o.quantity) for o in rig.broker.placed] == [
        (CE, Side.SELL, LOT)
    ]


def test_a_blocked_entry_that_is_working_is_cancelled() -> None:
    rig = Rig(max_daily_loss="100")
    order = rig.order()
    rig.send(order)
    rig.portfolio.pnl[ONE] = D(-100)
    rig.risk.on_fill(
        FillEvent(
            ts=rig.clock.now(), fill_id="X", order_id="X", intent_id="X", strategy_id=ONE,
            broker=NAME, instrument_id=CE, side=Side.BUY, quantity=1, price=D(1),
        )
    )
    rig.oms.cancel_blocked_entries()
    rig.pump()
    assert rig.status(order) is C


def test_a_disabled_strategys_own_positions_are_flattened() -> None:
    rig = Rig()
    rig.hold(LOT, CE, ONE)
    rig.hold(LOT, CE, TWO)
    rig.risk.block_strategy(ONE)
    rig.oms.flatten(ONE, "made up")
    rig.pump()
    assert [o.intent.strategy_id for o in rig.broker.placed] == [ONE]


@pytest.mark.parametrize("flatten", [False, True])
def test_a_kill_cancels_and_flattens_only_if_told_to(flatten: bool) -> None:
    rig = Rig(flatten_on_kill=flatten)
    rig.hold(LOT)
    entry = rig.order(instrument=OTHER)
    rig.send(entry)
    rig.risk.trigger_kill_switch("made up", "operator")
    rig.oms.on_kill()
    rig.pump()
    assert rig.status(entry) is C
    sent = [o for o in rig.broker.placed if o.intent.side is Side.SELL]
    assert [o.quantity for o in sent] == ([LOT] if flatten else [])


def test_a_restart_that_may_only_reduce_goes_on_flattening(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    Rig(store=stores(path), state=stores(path)).risk.reduce_only("the feature engine failed")
    holdings = Holdings()
    holdings.held[(CE, ONE)] = LOT
    again = Rig(store=stores(path), state=stores(path), portfolio=holdings)
    run(again.oms.restore())
    again.pump()
    assert [o.quantity for o in again.broker.placed] == [LOT]
    assert again.oms.working() != ()


def test_the_same_run_twice_gives_the_same_orders_and_tags() -> None:
    def one_run() -> list[tuple[str, int, Side]]:
        rig = Rig()
        entry = rig.order(lots=2)
        rig.send(entry)
        rig.fill(entry)
        rig.clock.advance_to(rig.clock.now() + timedelta(minutes=5))
        rig.oms.flatten(None, "made up")
        rig.pump()
        return [(o.client_tag, o.quantity, o.intent.side) for o in rig.broker.placed]

    first = one_run()
    assert len(first) == 2 and first == one_run()


def test_an_order_over_the_freeze_quantity_goes_as_its_slices() -> None:
    rig = Rig(freeze_quantity={"NIFTY": 2 * LOT})
    rig.send(rig.order(lots=3))
    assert [o.quantity for o in rig.broker.placed] == [2 * LOT, LOT]
    assert len({o.client_tag for o in rig.broker.placed}) == 2
    assert sum(w.quantity for w in rig.oms.working()) == 3 * LOT
