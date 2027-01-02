"""The risk engine (task card P5-2). Every price, quantity and limit is made up."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import perf_counter
from typing import Any

import pytest

from trading.app.engine import Engine, RunStatus, build_engine
from trading.app.profiles import ProfileError
from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.config import ConfigError, RiskConfig, RunConfig, parse_config
from trading.core.events import (
    BarEvent,
    Event,
    FillEvent,
    KillSwitchTriggered,
    OrderIntent,
    ResolvedOrder,
    RiskReject,
    SessionStatusChanged,
    SystemAlert,
    TickEvent,
)
from trading.core.models import (
    Approved,
    InstrumentRecord,
    InstrumentSnapshot,
    Margin,
    Position,
    Rejected,
    RiskDecision,
    TradingSession,
)
from trading.core.types import (
    AtmOffset,
    BrokerName,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    OptionType,
    OrderType,
    SessionState,
    Severity,
    Side,
    StrategyId,
    Timeframe,
)
from trading.execution.killswitch import MemoryRiskState
from trading.execution.risk import RiskEngine, WorkingOrder
from trading.execution.tags import order_tag
from trading.instruments.master import SnapshotInstrumentMaster
from trading.portfolio.pnl import Portfolio
from trading.storage.sqlite import StorageError

D = Decimal
ROOT = Path(__file__).parents[1]
DAY = date(2026, 1, 6)
MINUTE = Timeframe("1m")
SPOT = InstrumentId("NSE:NIFTY50")
CE = InstrumentId("NFO:MADEUP:CE")
OTHER = InstrumentId("NFO:MADEUP:PE")
ONE, TWO = StrategyId("one"), StrategyId("two")
LOT = 65


def at(hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(DAY.year, DAY.month, DAY.day, hour, minute, second, tzinfo=EXCHANGE_TZ)


def record(instrument: InstrumentId) -> InstrumentRecord:
    return InstrumentRecord(
        instrument_id=instrument, kind=InstrumentKind.OPT, exchange="NFO", underlying="NIFTY",
        expiry=DAY, strike=D(100), opt_type=OptionType.CE, isin=None, lot_size=LOT,
        tick_size=D("0.05"), valid_from=date(2025, 1, 1), valid_to=None, brokers=(),
    )


SNAPSHOT = InstrumentSnapshot("made-up", at(8), (record(CE), record(OTHER)))


def bar(end: datetime, close: str = "100", instrument: InstrumentId = CE) -> BarEvent:
    start = end - timedelta(minutes=1)
    price = D(close)
    return BarEvent(
        ts=end, instrument_id=instrument, timeframe=MINUTE, open=price, high=price, low=price,
        close=price, volume=1, start_ts=start, end_ts=end,
    )


class Market:
    def __init__(self) -> None:
        self.closed: list[BarEvent] = [bar(at(10)), bar(at(10), instrument=OTHER)]

    def bars(self, instrument_id: InstrumentId, timeframe: Timeframe, n: int) -> Sequence[BarEvent]:
        return [b for b in self.closed if b.instrument_id == instrument_id][-n:]


class Holdings:
    def __init__(self) -> None:
        self.held: dict[tuple[InstrumentId, StrategyId], int] = {}
        self.pnl: dict[StrategyId, Decimal] = {}

    def position(
        self, instrument_id: InstrumentId, strategy_id: StrategyId | None = None
    ) -> Position | None:
        quantity = sum(
            q for (i, s), q in self.held.items()
            if i == instrument_id and strategy_id in (None, s)
        )
        if not quantity:
            return None
        return Position(instrument_id, BrokerName("simulated"), strategy_id, quantity, D(100))

    def positions(self, strategy_id: StrategyId | None = None) -> Sequence[Position]:
        return tuple(
            Position(i, BrokerName("simulated"), s, q, D(100))
            for (i, s), q in self.held.items()
            if q and strategy_id in (None, s)
        )

    def day_pnl(self, strategy_id: StrategyId | None = None) -> Decimal:
        if strategy_id is None:
            return sum(self.pnl.values(), D(0))
        return self.pnl.get(strategy_id, D(0))


class Rig:
    def __init__(
        self,
        *,
        state: MemoryRiskState | None = None,
        margin: str | None = None,
        orders_allowed: bool = True,
        now: datetime | None = None,
        **limits: Any,
    ) -> None:
        self.clock = SimClock(now or at(10, 0, 30), lambda *_: None, lambda: False, lambda: None)
        self.market = Market()
        self.portfolio = Holdings()
        self.state = state or MemoryRiskState()
        self.events: list[Event] = []
        self.working: list[WorkingOrder] = []
        self.margin_available = None if margin is None else D(margin)
        self.risk = RiskEngine(
            clock=self.clock,
            market=self.market,  # type: ignore[arg-type]
            portfolio=self.portfolio,
            master=SnapshotInstrumentMaster(SNAPSHOT),
            underlying_of=lambda _instrument: "NIFTY",
            session_for=lambda _instrument, day: TradingSession(
                "NSE", day, at(9, 15), at(15, 30)
            ),
            settings=RiskConfig.model_validate(
                {"daily_loss_action": "kill_switch", **limits}
            ),
            state=self.state,
            emit=self.events.append,
            margin=None if margin is None else self._margin,
            working=lambda: tuple(self.working),
            orders_allowed=orders_allowed,
        )
        self.risk.restore()
        self._count = 0

    def _margin(self) -> Margin:
        assert self.margin_available is not None
        return Margin(available=self.margin_available, used=D(0))

    def order(
        self,
        side: Side = Side.BUY,
        lots: int = 1,
        *,
        exit_of: bool = False,
        instrument: InstrumentId = CE,
        strategy: StrategyId = ONE,
        name: str = "",
        limit: str | None = None,
    ) -> ResolvedOrder:
        self._count += 1
        intent_id = name or f"intent-{self._count}"
        spec = None if exit_of else InstrumentSpec(
            underlying="NIFTY", kind=InstrumentKind.OPT, opt_type=OptionType.CE,
            expiry_rule="weekly_nearest", strike_rule=AtmOffset(0),
        )
        intent = OrderIntent(
            ts=self.clock.now(), intent_id=intent_id, strategy_id=strategy, side=side, lots=lots,
            order_type=OrderType.MARKET if limit is None else OrderType.LIMIT,
            limit_price=None if limit is None else D(limit),
            spec=spec, instrument_id=instrument if exit_of else None,
        )
        return ResolvedOrder(
            ts=self.clock.now(), intent=intent, instrument_id=instrument, quantity=lots * LOT,
            lot_size=LOT, client_tag=order_tag(intent_id),
        )

    def exit(self, side: Side = Side.SELL, lots: int = 1, **more: Any) -> ResolvedOrder:
        return self.order(side, lots, exit_of=True, **more)

    def hold(self, lots: int, instrument: InstrumentId = CE, strategy: StrategyId = ONE) -> None:
        self.portfolio.held[instrument, strategy] = lots * LOT


def passed(decision: RiskDecision) -> tuple[ResolvedOrder, ...]:
    assert isinstance(decision, Approved), decision
    return decision.orders


def refused(decision: RiskDecision) -> str:
    assert isinstance(decision, Rejected), decision
    return decision.check


# --- each check, just inside and just outside -----------------------------------------------


def test_with_no_limit_set_an_order_passes_as_it_is() -> None:
    rig = Rig()
    order = rig.order()
    assert passed(rig.risk.check(order)) == (order,)
    assert rig.events == []


def test_a_rejection_is_published_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    rig = Rig(max_order_lots=1)
    order = rig.order(lots=2)
    assert refused(rig.risk.check(order)) == "order_size"
    [event] = rig.events
    assert isinstance(event, RiskReject)
    assert (event.intent_id, event.check) == (order.intent.intent_id, "order_size")
    assert "order_size" in caplog.text


def test_max_order_size() -> None:
    rig = Rig(max_order_lots=2)
    passed(rig.risk.check(rig.order(lots=2)))
    assert refused(rig.risk.check(rig.order(lots=3))) == "order_size"


def test_position_limit_of_one_strategy() -> None:
    rig = Rig(max_position_lots_per_strategy=3)
    rig.hold(2)
    rig.hold(5, OTHER, TWO)  # another strategy's does not count
    passed(rig.risk.check(rig.order(lots=1)))
    assert refused(rig.risk.check(rig.order(lots=2))) == "position_strategy"


def test_position_limit_of_the_account() -> None:
    rig = Rig(max_position_lots=5)
    rig.hold(4, OTHER, TWO)
    passed(rig.risk.check(rig.order(lots=1)))
    assert refused(rig.risk.check(rig.order(lots=2))) == "position_total"


def test_working_entries_count_towards_a_position_limit() -> None:
    rig = Rig(max_position_lots=2)
    rig.working.append(WorkingOrder("TAG", CE, ONE, Side.BUY, LOT))
    passed(rig.risk.check(rig.order(lots=1)))
    assert refused(rig.risk.check(rig.order(lots=2))) == "position_total"


def test_daily_loss_of_one_strategy_blocks_only_that_strategy() -> None:
    rig = Rig(max_daily_loss_per_strategy="1000")
    rig.portfolio.pnl[ONE] = D("-999.99")
    passed(rig.risk.check(rig.order()))
    rig.portfolio.pnl[ONE] = D(-1000)  # the limit is reached
    assert refused(rig.risk.check(rig.order())) == "daily_loss_strategy"
    passed(rig.risk.check(rig.order(strategy=TWO)))
    assert not rig.risk.killed


def test_daily_loss_of_the_account_triggers_the_kill_switch() -> None:
    rig = Rig(max_daily_loss="1000")
    rig.portfolio.pnl[ONE] = D("-999.99")
    passed(rig.risk.check(rig.order()))
    rig.portfolio.pnl[TWO] = D("-0.01")
    assert refused(rig.risk.check(rig.order())) == "daily_loss"
    assert rig.risk.killed
    [trigger] = [e for e in rig.events if isinstance(e, KillSwitchTriggered)]
    assert trigger.triggered_by == "max_loss"


def triggers(events: Sequence[Event]) -> list[KillSwitchTriggered]:
    return [e for e in events if isinstance(e, KillSwitchTriggered)]


def test_the_loss_is_watched_on_a_fill() -> None:
    rig = Rig(max_daily_loss="1000")
    rig.portfolio.pnl[ONE] = D(-999)
    rig.risk.on_fill(bought("100"))
    assert not rig.risk.killed
    rig.portfolio.pnl[ONE] = D(-1000)
    rig.risk.on_fill(bought("100"))
    rig.risk.on_fill(bought("100"))
    assert len(triggers(rig.events)) == 1


def test_the_loss_is_watched_on_a_bar_of_a_held_contract_once_a_minute() -> None:
    rig = Rig(max_daily_loss="1000")
    rig.hold(1)
    rig.risk.on_fill(bought("100"))  # the watch learns what is held
    rig.risk.on_bar(bar(at(10)))
    rig.portfolio.pnl[ONE] = D(-1000)
    rig.risk.on_bar(bar(at(10)))  # the same minute
    rig.risk.on_bar(bar(at(10, 1), instrument=OTHER))  # not held
    assert not rig.risk.killed
    rig.risk.on_bar(bar(at(10, 1)))
    assert rig.risk.killed


def test_a_position_carried_into_a_restart_is_watched() -> None:
    rig = Rig(max_daily_loss="1000")
    rig.hold(1)
    rig.risk.restore()
    rig.portfolio.pnl[ONE] = D(-1000)
    rig.risk.on_bar(bar(at(10)))
    assert rig.risk.killed


class Prices:
    """A made-up price for every contract, for a real portfolio."""

    def __init__(self) -> None:
        self.tick = TickEvent(
            ts=at(10), instrument_id=CE, price=D(100), volume_delta=1, recv_ts=at(10),
            source=BrokerName("simulated"),
        )

    def latest(self, _instrument_id: InstrumentId) -> TickEvent:
        return self.tick

    def bars(self, _instrument_id: InstrumentId, _timeframe: Timeframe, _n: int) -> list[BarEvent]:
        return []


class CountingPortfolio(Portfolio):
    asked = 0

    def day_pnl(self, strategy_id: StrategyId | None = None) -> Decimal:
        self.asked += 1
        return super().day_pnl(strategy_id)


def test_the_loss_watch_costs_little_over_a_million_bars() -> None:
    """1,000 holdings and 1,000 minutes of a bar for each: the portfolio is asked once a minute.
    The time is printed (pytest -s); it is not asserted, as it depends on the machine.
    """
    contracts = [InstrumentId(f"NFO:MADEUP:{n}") for n in range(1000)]
    clock = SimClock(at(10), lambda *_: None, lambda: False, lambda: None)
    portfolio = CountingPortfolio(clock, Prices())  # type: ignore[arg-type]
    for n, contract in enumerate(contracts):
        portfolio.on_fill(replace(bought("100"), fill_id=f"f{n}", instrument_id=contract))
    risk = RiskEngine(
        clock=clock, market=Prices(), portfolio=portfolio,  # type: ignore[arg-type]
        master=SnapshotInstrumentMaster(SNAPSHOT), underlying_of=lambda _i: "NIFTY",
        session_for=lambda _i, _d: None, settings=RiskConfig.model_validate(
            {"max_daily_loss": "1000", "daily_loss_action": "kill_switch"}
        ),
        state=MemoryRiskState(), emit=lambda _event: None,
    )
    risk.restore()
    spent = 0.0
    for minute in range(1000):
        end = at(10) + timedelta(minutes=minute)
        events = [bar(end, instrument=contract) for contract in contracts]
        started = perf_counter()
        for event in events:
            risk.on_bar(event)
        spent += perf_counter() - started
    assert portfolio.asked == 1000
    print(f"1,000,000 bar events, 1,000 holdings: {spent:.2f} s in the loss watch")


def test_margin_for_a_buy() -> None:
    rig = Rig(margin="6500")  # one lot at the last close of 100
    passed(rig.risk.check(rig.order()))
    rig.margin_available = D("6499.99")
    assert refused(rig.risk.check(rig.order())) == "margin"


def test_margin_of_a_limit_buy_uses_the_limit() -> None:
    rig = Rig(margin="6435")  # 65 at 99
    passed(rig.risk.check(rig.order(limit="99")))
    assert refused(rig.risk.check(rig.order(limit="99.05"))) == "margin"


def test_the_margin_of_an_opening_sell_is_not_computed_so_it_is_refused() -> None:
    rig = Rig(margin="1000000")
    assert refused(rig.risk.check(rig.order(Side.SELL))) == "margin"


def test_without_a_margin_source_an_opening_sell_is_not_ruled_out() -> None:
    rig = Rig()
    passed(rig.risk.check(rig.order(Side.SELL)))


def test_quote_age() -> None:
    rig = Rig(max_quote_age_seconds=30)  # the clock is 30 s after the last close
    passed(rig.risk.check(rig.order()))
    rig.clock.advance_to(at(10, 0, 31))
    assert refused(rig.risk.check(rig.order())) == "quote"


def test_no_bar_is_no_quote() -> None:
    rig = Rig(max_quote_age_seconds=30)
    rig.market.closed = []
    assert refused(rig.risk.check(rig.order())) == "quote"


def test_order_rate() -> None:
    rig = Rig(max_orders_per_minute=2)
    passed(rig.risk.check(rig.order()))
    passed(rig.risk.check(rig.order()))
    assert refused(rig.risk.check(rig.order())) == "order_rate"
    rig.clock.advance_to(at(10, 1, 30))  # a minute after the first two
    passed(rig.risk.check(rig.order()))


def test_the_children_of_a_slice_count_towards_the_order_rate() -> None:
    rig = Rig(max_orders_per_minute=2, freeze_quantity={"NIFTY": LOT})
    assert refused(rig.risk.check(rig.order(lots=3))) == "order_rate"
    passed(rig.risk.check(rig.order(lots=2)))


@pytest.mark.parametrize(
    ("moment", "inside"),
    [
        (at(9, 19, 59), False),
        (at(9, 20), True),
        (at(14, 59, 59), True),
        (at(15, 0), False),
    ],
)
def test_trading_window(moment: datetime, inside: bool) -> None:
    rig = Rig(now=moment, trading_window={"start": "09:20", "end": "15:00"})
    decision = rig.risk.check(rig.order())
    assert isinstance(decision, Approved) is inside


def test_a_duplicate_intent_is_refused_and_still_is_after_a_restart() -> None:
    first = Rig()
    passed(first.risk.check(first.order(name="same")))
    assert refused(first.risk.check(first.order(name="same"))) == "duplicate"
    again = Rig(state=first.state)
    assert refused(again.risk.check(again.order(name="same"))) == "duplicate"


def test_a_refused_intent_may_be_sent_again() -> None:
    rig = Rig(max_orders_per_minute=1)
    passed(rig.risk.check(rig.order(name="first")))
    assert refused(rig.risk.check(rig.order(name="second"))) == "order_rate"
    rig.clock.advance_to(at(10, 2))
    passed(rig.risk.check(rig.order(name="second")))


def test_the_mode_guard_refuses_everything() -> None:
    rig = Rig(orders_allowed=False)
    rig.hold(1)
    assert refused(rig.risk.check(rig.order())) == "mode"
    assert refused(rig.risk.check(rig.exit())) == "mode"


def test_a_check_that_fails_rejects_the_order() -> None:
    rig = Rig(max_position_lots=5)
    rig.portfolio.held[InstrumentId("NFO:UNKNOWN"), ONE] = LOT  # its lot size is not known
    assert refused(rig.risk.check(rig.order())) == "error"


def test_before_the_state_is_read_nothing_passes() -> None:
    rig = Rig()
    unread = RiskEngine(
        clock=rig.clock,
        market=rig.market,  # type: ignore[arg-type]
        portfolio=rig.portfolio,
        master=SnapshotInstrumentMaster(SNAPSHOT),
        underlying_of=lambda _instrument: "NIFTY",
        session_for=lambda _instrument, _day: None,
        settings=RiskConfig(),
        state=MemoryRiskState(),
        emit=rig.events.append,
    )
    assert refused(unread.check(rig.order())) == "error"


# --- slicing --------------------------------------------------------------------------------


def test_an_order_at_the_freeze_quantity_is_not_sliced() -> None:
    rig = Rig(freeze_quantity={"NIFTY": 2 * LOT})
    order = rig.order(lots=2)
    assert passed(rig.risk.check(order)) == (order,)


def test_a_larger_order_is_sliced_into_whole_lots_each_with_its_own_tag() -> None:
    rig = Rig(freeze_quantity={"NIFTY": 2 * LOT + 10})
    order = rig.order(lots=5, name="big")
    children = passed(rig.risk.check(order))
    assert [c.quantity for c in children] == [130, 130, 65]
    assert [c.client_tag for c in children] == [order_tag("big", i) for i in range(3)]
    assert {c.intent for c in children} == {order.intent}


def test_a_freeze_quantity_below_one_lot_refuses_the_order() -> None:
    rig = Rig(freeze_quantity={"NIFTY": LOT - 1})
    assert refused(rig.risk.check(rig.order())) == "freeze"


def test_an_entry_of_an_underlying_with_no_freeze_quantity_is_refused_an_exit_is_not() -> None:
    rig = Rig(freeze_quantity={"SENSEX": 20})
    rig.hold(1)
    assert refused(rig.risk.check(rig.order())) == "freeze"
    passed(rig.risk.check(rig.exit()))


# --- reducing orders ------------------------------------------------------------------------


def test_an_exit_passes_every_limit_on_entries() -> None:
    rig = Rig(
        max_order_lots=1, max_position_lots=1, max_daily_loss_per_strategy="1",
        max_quote_age_seconds=1, max_orders_per_minute=1, margin="0",
        trading_window={"start": "09:20", "end": "09:30"}, freeze_quantity={"NIFTY": 2 * LOT},
    )
    rig.hold(5)
    rig.portfolio.pnl[ONE] = D(-1000)
    rig.market.closed = []
    assert [c.quantity for c in passed(rig.risk.check(rig.exit(lots=5)))] == [130, 130, 65]


def test_a_short_position_is_reduced_by_a_buy() -> None:
    rig = Rig()
    rig.risk.trigger_kill_switch("made up", "operator")
    rig.hold(-2)
    passed(rig.risk.check(rig.exit(Side.BUY, 2)))
    assert refused(rig.risk.check(rig.exit(Side.SELL))) == "not_reducing"


def test_an_exit_of_more_than_is_held_less_working_exits_is_refused() -> None:
    rig = Rig()
    rig.hold(3)
    rig.working.append(WorkingOrder("TAG", CE, ONE, Side.SELL, 2 * LOT))
    assert refused(rig.risk.check(rig.exit(lots=2))) == "not_reducing"
    passed(rig.risk.check(rig.exit(lots=1)))


def test_an_exit_of_nothing_held_is_refused() -> None:
    rig = Rig()
    rig.hold(1, strategy=TWO)
    assert refused(rig.risk.check(rig.exit())) == "not_reducing"


# --- at send --------------------------------------------------------------------------------


def test_a_queued_entry_approved_before_a_fault_is_rejected_at_send() -> None:
    rig = Rig()
    [order] = passed(rig.risk.check(rig.order()))
    rig.working.append(WorkingOrder(order.client_tag, CE, ONE, Side.BUY, LOT))
    assert passed(rig.risk.check_send(order)) == (order,)
    rig.risk.reduce_only("made-up fault")
    assert refused(rig.risk.check_send(order)) == "reduce_only"


def test_an_exit_is_not_counted_against_itself_at_send() -> None:
    rig = Rig()
    rig.hold(1)
    [order] = passed(rig.risk.check(rig.exit()))
    rig.working.append(WorkingOrder(order.client_tag, CE, ONE, Side.SELL, LOT))
    rig.risk.trigger_kill_switch("made up", "operator")
    assert passed(rig.risk.check_send(order)) == (order,)


def test_an_exit_whose_position_has_gone_is_rejected_at_send() -> None:
    rig = Rig()
    rig.hold(1)
    [order] = passed(rig.risk.check(rig.exit()))
    rig.portfolio.held.clear()
    assert refused(rig.risk.check_send(order)) == "not_reducing"


def test_the_window_is_checked_again_at_send() -> None:
    rig = Rig(trading_window={"start": "09:20", "end": "10:01"})
    [order] = passed(rig.risk.check(rig.order()))
    rig.clock.advance_to(at(10, 1))
    assert refused(rig.risk.check_send(order)) == "trading_window"


# --- faults ---------------------------------------------------------------------------------


def test_reduce_only_refuses_entries_and_passes_exits() -> None:
    rig = Rig()
    rig.hold(1)
    rig.risk.reduce_only("the feature engine failed")
    assert refused(rig.risk.check(rig.order())) == "reduce_only"
    passed(rig.risk.check(rig.exit()))
    assert not rig.risk.killed


def test_a_blocked_strategy_can_only_reduce() -> None:
    rig = Rig()
    rig.hold(1)
    rig.risk.block_strategy(ONE)
    assert refused(rig.risk.check(rig.order())) == "strategy_disabled"
    passed(rig.risk.check(rig.exit()))
    passed(rig.risk.check(rig.order(strategy=TWO)))


# --- lockout_day ----------------------------------------------------------------------------


def alerts(events: Sequence[Event]) -> list[SystemAlert]:
    return [e for e in events if isinstance(e, SystemAlert)]


def locking(**limits: Any) -> Rig:
    limits.setdefault("max_daily_loss", "1000")
    return Rig(daily_loss_action="lockout_day", **limits)


def test_a_lockout_blocks_entries_for_the_day_and_passes_exits() -> None:
    rig = locking()
    rig.hold(1)
    [queued] = passed(rig.risk.check(rig.order()))
    rig.portfolio.pnl[ONE] = D(-1000)
    rig.risk.on_fill(bought("100"))
    rig.portfolio.pnl[ONE] = D(0)  # a loss that recovers does not reopen the day
    rig.risk.on_fill(bought("100"))
    assert refused(rig.risk.check(rig.order())) == "daily_loss"
    assert refused(rig.risk.check(rig.order(strategy=TWO))) == "daily_loss"
    assert refused(rig.risk.check_send(queued)) == "daily_loss"
    passed(rig.risk.check(rig.exit()))
    assert not rig.risk.killed and not triggers(rig.events)
    [alert] = alerts(rig.events)
    assert alert.severity is Severity.CRITICAL


def test_a_lockout_clears_at_the_next_session() -> None:
    rig = locking()
    rig.portfolio.pnl[ONE] = D(-1000)
    assert refused(rig.risk.check(rig.order())) == "daily_loss"
    rig.portfolio.pnl[ONE] = D(0)
    rig.clock.advance_to(at(10) + timedelta(days=1))
    passed(rig.risk.check(rig.order()))


def test_a_lockout_is_still_there_after_a_restart() -> None:
    first = locking()
    first.portfolio.pnl[ONE] = D(-1000)
    first.risk.on_fill(bought("100"))
    again = locking(state=first.state)
    assert refused(again.risk.check(again.order())) == "daily_loss"
    assert not alerts(again.events)


def test_a_strategy_limit_locks_out_that_strategy_only() -> None:
    rig = locking(max_daily_loss=None, max_daily_loss_per_strategy="1000")
    rig.portfolio.pnl[ONE] = D(-1000)
    rig.risk.on_fill(bought("100"))  # strategy one's fill
    rig.portfolio.pnl[ONE] = D(0)
    assert refused(rig.risk.check(rig.order())) == "daily_loss_strategy"
    passed(rig.risk.check(rig.order(strategy=TWO)))
    assert len(alerts(rig.events)) == 1


def test_a_lockout_that_cannot_be_saved_still_holds() -> None:
    class Unsaved(MemoryRiskState):
        def add_lockout(self, day: date, strategy_id: str, ts: datetime) -> None:
            raise StorageError("made up")

    rig = locking(state=Unsaved())
    rig.portfolio.pnl[ONE] = D(-1000)
    rig.risk.on_fill(bought("100"))
    rig.portfolio.pnl[ONE] = D(0)
    assert refused(rig.risk.check(rig.order())) == "daily_loss"
    assert len(alerts(rig.events)) == 2  # the lockout, and that it is not saved


@pytest.mark.parametrize("limit", ["max_daily_loss", "max_daily_loss_per_strategy"])
def test_a_daily_loss_limit_needs_an_action(limit: str) -> None:
    text = f'mode: backtest\nfeed: {{name: replay}}\nrisk:\n  {limit}: "1000"\n'
    with pytest.raises(ConfigError, match="daily_loss_action"):
        parse_config(text)
    parse_config(text + "  daily_loss_action: lockout_day\n")
    parse_config(text + "  daily_loss_action: kill_switch\n")
    with pytest.raises(ConfigError, match="daily_loss_action"):
        parse_config(text + "  daily_loss_action: flatten\n")


# --- feed and broker faults -----------------------------------------------------------------


def test_a_connection_fault_blocks_entries_alerts_once_and_flattens_nothing() -> None:
    rig = Rig()
    rig.hold(1)
    rig.risk.connection_fault("made-up fault")
    rig.risk.connection_fault("made-up fault")
    assert refused(rig.risk.check(rig.order())) == "reduce_only"
    passed(rig.risk.check(rig.exit()))
    assert not rig.risk.killed and not triggers(rig.events)
    [alert] = alerts(rig.events)
    assert alert.severity is Severity.CRITICAL


@pytest.mark.parametrize(
    ("state", "blocked"),
    [
        (SessionState.VALID, False),
        (SessionState.EXPIRING, False),
        (SessionState.EXPIRED, True),
        (SessionState.FAILED, True),
        (SessionState.OPERATOR_NEEDED, True),
    ],
)
def test_a_broker_session_fault_blocks_entries(state: SessionState, blocked: bool) -> None:
    run = engine()
    assert run.risk is not None
    run.risk.restore()
    run.bus.publish(SessionStatusChanged(ts=at(10), broker=BrokerName("zerodha"), state=state))
    run.bus.dispatch_pending()
    decision = run.risk.check(Rig().order())
    assert isinstance(decision, Rejected) is blocked


# --- the configuration ----------------------------------------------------------------------


def test_the_example_risk_section_parses_and_says_it_is_a_placeholder() -> None:
    text = (ROOT / "config" / "example-backtest.yaml").read_text(encoding="utf-8")
    above, block = text.split("\n# risk:\n")
    assert "PLACEHOLDER" in above
    lines = "\n".join(line.removeprefix("#") for line in block.splitlines())
    config = parse_config(f"mode: backtest\nfeed: {{name: replay}}\nrisk:\n{lines}\n")
    assert config.risk is not None
    assert config.risk.missing_limits() == []
    assert config.risk.daily_loss_action == "lockout_day"


def test_the_missing_limits_are_named() -> None:
    assert RiskConfig(max_order_lots=1).missing_limits() == [
        "max_position_lots_per_strategy", "max_position_lots", "max_daily_loss_per_strategy",
        "max_daily_loss", "daily_loss_action", "max_quote_age_seconds", "max_orders_per_minute",
        "trading_window",
        "freeze_quantity",
        "safety_net_time",
        "flatten_on_kill",
    ]


@pytest.mark.parametrize(
    "line",
    [
        "max_order_lots: 0",
        "max_daily_loss: 1000.5",  # money is written as a string
        "trading_window: {start: 09:20, end: 15:00}",  # YAML reads 15:00 as the number 900
        'trading_window: {start: "15:00", end: "09:20"}',
        'trading_window: {start: "9.20", end: "15:00"}',
    ],
)
def test_a_limit_that_cannot_be_meant_is_refused(line: str) -> None:
    text = f"mode: backtest\nfeed: {{name: replay}}\nrisk:\n  {line}\n"
    with pytest.raises(ConfigError, match="risk"):
        parse_config(text)


@pytest.mark.parametrize("mode", ["paper", "live"])
def test_paper_and_live_do_not_start_without_every_limit(mode: str) -> None:
    broker = {"broker": {"name": "zerodha"}} if mode == "live" else {}
    config = RunConfig.model_validate(
        {
            "mode": mode,
            "feed": {"name": "replay"},
            "calendar_dir": str(ROOT / "tests" / "fixtures" / "calendars"),
            "risk": {"max_order_lots": 1},
            **broker,
        }
    )
    with pytest.raises(ProfileError):
        build_engine(config, confirm_live=True)


# --- in the engine --------------------------------------------------------------------------


def engine(**changes: Any) -> Engine:
    bars = [bar(at(10, m), instrument=SPOT) for m in range(1, 4)]

    def source(wanted: AbstractSet[InstrumentId]) -> Iterator[tuple[datetime, BarEvent]]:
        return iter([(b.end_ts, b) for b in bars])

    more = {k: changes.pop(k) for k in ("fills_db", "run_id", "instrument_data") if k in changes}
    more.setdefault("instrument_data", SNAPSHOT)
    config = RunConfig.model_validate(
        {
            "mode": "backtest",
            "feed": {"name": "replay"},
            "calendar_dir": str(ROOT / "config" / "calendars"),
            "resolver": {
                "spot_instruments": {"NIFTY": SPOT},
                "next_expiry_below_days": 0,
                "spot_max_age_seconds": 120,
            },
            "risk": {"max_daily_loss": "1000", "daily_loss_action": "kill_switch"},
            **changes,
        }
    )
    return build_engine(
        config, source=source, instruments=(SPOT, CE), first_bar_end=lambda _i, _d: None, **more
    )


def bought(price: str, fees: str = "0") -> FillEvent:
    return FillEvent(
        ts=at(10), fill_id="made-up-1", order_id="o", intent_id="i", strategy_id=ONE,
        broker=BrokerName("simulated"), instrument_id=CE, side=Side.BUY, quantity=LOT,
        price=D(price), fees=D(fees),
    )


def test_without_a_risk_section_there_is_no_risk_engine() -> None:
    assert engine(risk=None).risk is None


def test_a_risk_section_needs_instrument_data() -> None:
    with pytest.raises(ProfileError, match="instrument data"):
        engine(instrument_data=None, resolver=None)


def test_the_engine_kill_switch_is_kept_and_a_restart_is_still_killed(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    first = engine(fills_db=path)
    first.kill("made up")
    assert first.risk is not None and first.risk.killed
    again = engine(fills_db=path, run_id=first.run_id)
    again.start()
    assert again.risk is not None and again.risk.killed
    # The run goes on, so that a position can be flattened.
    assert again.status is RunStatus.FINISHED


def test_the_loss_limit_ends_a_run_with_the_kill_switch_on() -> None:
    run = engine()
    run.bus.publish(bought("100", fees="1000"))
    run.start()
    assert run.risk is not None and run.risk.killed
    assert run.status is RunStatus.KILLED


def test_failed_features_make_the_account_reduce_only() -> None:
    run = engine()
    assert run.risk is not None
    run.risk.restore()
    run._on_features_failed("made up")
    order = Rig().order()
    assert refused(run.risk.check(order)) == "reduce_only"


def test_reduce_only_is_kept_across_a_restart_and_a_connection_fault_is_not() -> None:
    state = MemoryRiskState()
    Rig(state=state).risk.connection_fault("the made-up session is failed")
    assert Rig(state=state).risk.entries_blocked(ONE) is None
    Rig(state=state).risk.reduce_only("the feature engine failed")
    again = Rig(state=state)
    assert again.risk.kept_reduce_only == "the feature engine failed"
    assert again.risk.entries_blocked(ONE) is not None


def test_entries_blocked_says_why_and_is_silent_otherwise() -> None:
    rig = Rig()
    assert rig.risk.entries_blocked(ONE) is None
    rig.risk.block_strategy(ONE)
    assert rig.risk.entries_blocked(ONE) == "the strategy is disabled"
    assert rig.risk.entries_blocked(TWO) is None
    rig.risk.trigger_kill_switch("made up", "operator")
    assert rig.risk.entries_blocked(TWO) == "the kill switch is on"
    assert rig.events and not [e for e in rig.events if isinstance(e, RiskReject)]
