"""Positions and profit or loss from fills (task card P5-5). All fills and prices are made up and
the expected values are worked by hand.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.events import BarEvent, FillEvent, TickEvent
from trading.core.models import Position
from trading.core.types import (
    BrokerName,
    InstrumentId,
    Mode,
    Side,
    StrategyId,
    Timeframe,
)
from trading.portfolio.pnl import Portfolio
from trading.portfolio.positions import PortfolioError
from trading.storage.sqlite import SqliteFillStore

CE = InstrumentId("NFO:MADEUP:CE")
PE = InstrumentId("NFO:MADEUP:PE")
A, B = StrategyId("a"), StrategyId("b")
BROKER = BrokerName("simulated")
MON, TUE = date(2026, 1, 5), date(2026, 1, 6)
D = Decimal


def moment(day: date, hour: int = 10, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=EXCHANGE_TZ)


class Market:
    """A made-up hub: latest ticks and closed 1m bars."""

    def __init__(self) -> None:
        self.ticks: dict[InstrumentId, TickEvent] = {}
        self.closed: dict[InstrumentId, BarEvent] = {}

    def latest(self, instrument_id: InstrumentId) -> TickEvent | None:
        return self.ticks.get(instrument_id)

    def recent(self, instrument_id: InstrumentId, n: int) -> Sequence[TickEvent]:
        return ()

    def bars(self, instrument_id: InstrumentId, timeframe: Timeframe, n: int) -> Sequence[BarEvent]:
        found = self.closed.get(instrument_id)
        return () if found is None else (found,)

    def mid(self, instrument_id: InstrumentId) -> Decimal | None:
        return None


class Run:
    """A portfolio with its own clock and market."""

    def __init__(self, path: Path | None = None, day: date = MON, run_id: str = "r1") -> None:
        self.clock = SimClock(moment(day), lambda *_: None, lambda: False, lambda: None)
        self.market = Market()
        self.left: list[int] = []
        store = None if path is None else SqliteFillStore(path, Mode.PAPER, run_id, per_run=False)
        self.book = Portfolio(self.clock, self.market, store, on_leftover=self.left.append)
        self.book.restore()
        self.fills = 0

    def to(self, day: date, hour: int = 10) -> None:
        self.clock.advance_to(moment(day, hour))

    def price(self, instrument_id: InstrumentId, price: str) -> None:
        now = self.clock.now()
        tick = TickEvent(
            ts=now, instrument_id=instrument_id, price=D(price), volume_delta=0, recv_ts=now,
            source=BROKER,
        )
        self.market.ticks[instrument_id] = tick
        self.book.on_tick(tick)

    def bar(self, instrument_id: InstrumentId, close: str) -> None:
        now = self.clock.now()
        value = D(close)
        bar = BarEvent(
            ts=now, instrument_id=instrument_id, timeframe=Timeframe("1m"), open=value,
            high=value, low=value, close=value, volume=0, start_ts=now, end_ts=now,
            source=BROKER,
        )
        self.market.closed[instrument_id] = bar
        self.book.on_bar(bar)

    def fill(
        self,
        side: Side,
        quantity: int,
        price: str,
        fees: str = "0",
        *,
        instrument_id: InstrumentId = CE,
        strategy_id: StrategyId = A,
        broker: BrokerName = BROKER,
        fill_id: str = "",
    ) -> FillEvent:
        self.fills += 1
        event = FillEvent(
            ts=self.clock.now(), fill_id=fill_id or f"f{self.fills}-{strategy_id}", order_id="o",
            intent_id="i", strategy_id=strategy_id, broker=broker, instrument_id=instrument_id,
            side=side, quantity=quantity, price=D(price), fees=D(fees),
        )
        self.book.on_fill(event)
        return event

    def held(self, instrument_id: InstrumentId = CE, strategy_id: StrategyId = A) -> Position:
        found = self.book.position(instrument_id, strategy_id)
        assert found is not None
        return found


def test_buys_partial_sells_a_flip_and_a_short_match_hand_worked_values() -> None:
    run = Run()
    run.fill(Side.BUY, 10, "100", "1")
    run.fill(Side.BUY, 10, "110", "1")
    held = run.held()
    assert (held.quantity, held.avg_price, held.realised_pnl) == (20, D(105), D(-2))
    run.fill(Side.SELL, 5, "120", "1")
    held = run.held()
    assert (held.quantity, held.avg_price, held.realised_pnl) == (15, D(105), D(72))
    run.fill(Side.SELL, 25, "90", "2")  # closes 15 and opens 10 short
    held = run.held()
    assert (held.quantity, held.avg_price, held.realised_pnl) == (-10, D(90), D(-155))
    run.price(CE, "85")
    assert run.held().unrealised_pnl == D(50)
    assert run.book.day_pnl() == D(-105)
    run.fill(Side.BUY, 10, "80")
    assert run.book.position(CE, A) is None and run.book.positions() == ()
    assert run.book.day_pnl(A) == D(-55)


def test_a_repeated_fill_id_changes_nothing(tmp_path: Path) -> None:
    run = Run(tmp_path / "fills.sqlite")
    event = run.fill(Side.BUY, 10, "100", "1")
    run.book.on_fill(event)
    assert run.held().quantity == 10 and run.book.day_pnl() == D(-1)
    again = Run(tmp_path / "fills.sqlite")
    again.book.on_fill(event)  # delivered again after the restart
    assert again.held().quantity == 10


def test_two_strategies_are_kept_apart_and_their_total_is_right() -> None:
    run = Run()
    run.fill(Side.BUY, 10, "100")
    run.fill(Side.BUY, 30, "120", strategy_id=B)
    run.price(CE, "130")
    assert run.held(strategy_id=A).quantity == 10 and run.held(strategy_id=B).quantity == 30
    assert [p.strategy_id for p in run.book.positions()] == [A, B]
    assert [p.strategy_id for p in run.book.positions(B)] == [B]
    total = run.book.position(CE)
    assert total is not None
    assert (total.strategy_id, total.quantity, total.avg_price) == (None, 40, D(115))
    assert total.unrealised_pnl == D(600)
    assert (run.book.day_pnl(A), run.book.day_pnl(B), run.book.day_pnl()) == (300, 300, 600)


def test_one_contract_at_two_brokers_is_not_added_up() -> None:
    run = Run()
    run.fill(Side.BUY, 10, "100")
    run.fill(Side.BUY, 10, "100", broker=BrokerName("other"), fill_id="f1-a")
    assert [p.quantity for p in run.book.positions(A)] == [10, 10]  # ids are per broker
    with pytest.raises(PortfolioError, match="more than one broker"):
        run.book.position(CE, A)


@pytest.mark.parametrize(("quantity", "price"), [(0, "100"), (-1, "100"), (1, "0")])
def test_an_impossible_fill_is_refused(quantity: int, price: str) -> None:
    with pytest.raises(PortfolioError):
        Run().fill(Side.BUY, quantity, price)


def test_a_replay_of_bars_marks_at_the_last_closed_bar_of_today() -> None:
    run = Run()
    run.fill(Side.BUY, 10, "100")
    assert run.held().unrealised_pnl == 0 and run.book.day_pnl() == 0  # no price yet
    run.bar(CE, "104")
    assert run.held().unrealised_pnl == D(40)
    run.to(TUE)
    assert run.held().unrealised_pnl == 0  # yesterday's bar is not a price of today
    assert run.book.day_pnl() == 0


def carried(path: Path) -> Run:
    """Bought on Monday, still held on Tuesday: first mark 110, then 115, then 4 are sold."""
    run = Run(path)
    run.fill(Side.BUY, 10, "100")
    run.price(CE, "103")
    assert run.left == []
    run.to(TUE)
    run.price(CE, "110")
    run.price(CE, "115")
    assert run.book.day_pnl() == D(50)
    run.fill(Side.SELL, 4, "120", "3")
    assert run.book.day_pnl() == D(67)  # 4 x 10 + 6 x 5 - 3, from the first mark of 110
    return run


def test_day_pnl_of_a_carried_position_counts_from_the_first_mark(tmp_path: Path) -> None:
    run = carried(tmp_path / "fills.sqlite")
    assert run.left == [1]  # flagged once
    assert [p.quantity for p in run.book.leftovers()] == [6]


def test_a_restart_rebuilds_the_positions_and_keeps_the_first_mark(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    before = carried(path)
    after = Run(path, TUE, run_id="r2")
    after.price(CE, "115")
    assert after.book.positions() != ()
    assert [(p.quantity, p.avg_price, p.realised_pnl) for p in after.book.positions()] == [
        (p.quantity, p.avg_price, p.realised_pnl) for p in before.book.positions()
    ]
    assert after.book.day_pnl() == D(67)
    assert after.left == [1]


def test_a_carried_position_closed_before_any_price_is_marked_at_the_fill() -> None:
    run = Run()
    run.fill(Side.BUY, 10, "100")
    run.to(TUE)
    run.fill(Side.SELL, 10, "130", "2")
    assert run.book.day_pnl() == D(-2)
    assert run.book.positions() == ()


def test_a_position_opened_today_and_restarted_is_not_flagged(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    Run(path).fill(Side.BUY, 10, "100", instrument_id=PE)
    again = Run(path)
    assert again.held(PE).quantity == 10 and again.left == []
