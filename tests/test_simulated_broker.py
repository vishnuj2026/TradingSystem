"""The simulated broker and the settle step (task card P5-4). Every bar, price, cost and quantity
is made up; the expected values are worked by hand.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from collections.abc import Set as AbstractSet
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from trading.app.engine import Engine, RunStatus, build_engine
from trading.app.profiles import ProfileError
from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.config import RunConfig, SimulatorConfig
from trading.core.events import (
    BarEvent,
    FillEvent,
    OrderIntent,
    OrderUpdate,
    ResolvedOrder,
    TickEvent,
)
from trading.core.models import InstrumentRecord, InstrumentSnapshot, TradingSession
from trading.core.types import (
    AtmOffset,
    BrokerName,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    OptionType,
    OrderStatus,
    OrderType,
    Side,
    StrategyId,
    Timeframe,
)
from trading.execution.brokers.costs import CostRow, CostTable
from trading.execution.brokers.simulated import SimulatedBroker, intrinsic_value
from trading.execution.tags import order_tag
from trading.instruments.master import SnapshotInstrumentMaster

D = Decimal
ROOT = Path(__file__).parents[1]
DAY, NEXT = date(2026, 1, 6), date(2026, 1, 7)  # DAY is the expiry
MINUTE = Timeframe("1m")
SPOT = InstrumentId("NSE:NIFTY50")
CE = InstrumentId("NFO:MADEUP:CE")
PE = InstrumentId("NFO:MADEUP:PE")
EQ = InstrumentId("NSE:MADEUP")
LOT = 65
NO_COSTS = CostTable(
    "made-up",
    (CostRow(date(2025, 1, 1), "made up", False, *(D(0),) * 7),),
)


def at(hour: int, minute: int = 0, second: int = 0, day: date = DAY) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=EXCHANGE_TZ)


def bar(
    start: datetime, o: str, h: str = "", lo: str = "", c: str = "", instrument: InstrumentId = CE
) -> BarEvent:
    end = start + timedelta(minutes=1)
    return BarEvent(
        ts=end, instrument_id=instrument, timeframe=MINUTE, open=D(o), high=D(h or o),
        low=D(lo or o), close=D(c or o), volume=1, start_ts=start, end_ts=end,
    )


def record(
    instrument: InstrumentId,
    kind: InstrumentKind = InstrumentKind.OPT,
    strike: str | None = "100",
    opt_type: OptionType | None = OptionType.CE,
    expiry: date | None = DAY,
) -> InstrumentRecord:
    exchange = instrument.split(":")[0]
    return InstrumentRecord(
        instrument_id=instrument, kind=kind, exchange=exchange, underlying="NIFTY",
        expiry=expiry, strike=None if strike is None else D(strike), opt_type=opt_type,
        isin=None, lot_size=LOT, tick_size=D("0.05"), valid_from=date(2025, 1, 1),
        valid_to=None, brokers=(),
    )


RECORDS = (
    record(SPOT, InstrumentKind.IDX, None, None, None),
    record(CE),
    record(PE, opt_type=OptionType.PE),
    record(EQ, InstrumentKind.EQ, None, None, None),
)
SNAPSHOT = InstrumentSnapshot("made-up", at(8), RECORDS)


def settings(**changes: Any) -> SimulatorConfig:
    data: dict[str, Any] = {
        "slippage_points": {"OPT": "1"},
        "capital": "1000000",
        "freeze_quantity": {"NIFTY": 1800},
    }
    data.update(changes)
    return SimulatorConfig.model_validate(data)


class Market:
    """A made-up hub that knows one last price for each instrument it has seen."""

    def __init__(self, *bars: BarEvent) -> None:
        self.closed = {b.instrument_id: b for b in bars}

    def latest(self, instrument_id: InstrumentId) -> TickEvent | None:
        return None

    def recent(self, instrument_id: InstrumentId, n: int) -> Sequence[TickEvent]:
        return ()

    def bars(self, instrument_id: InstrumentId, timeframe: Timeframe, n: int) -> Sequence[BarEvent]:
        found = self.closed.get(instrument_id)
        return () if found is None else (found,)

    def mid(self, instrument_id: InstrumentId) -> Decimal | None:
        return None


class Rig:
    def __init__(
        self,
        now: datetime | None = None,
        costs: CostTable = NO_COSTS,
        market: Market | None = None,
        **changes: Any,
    ) -> None:
        failures: list[object] = []
        self.failures = failures
        self.clock = SimClock(
            now or at(10, 0, 1), lambda *a: failures.append(a), lambda: False, lambda: None
        )
        self.events: list[OrderUpdate | FillEvent] = []
        self.market = market or Market(
            bar(at(9, 59), "100"), bar(at(9, 59), "100", instrument=PE),
        )
        self.broker = SimulatedBroker(
            clock=self.clock,
            market=self.market,
            master=SnapshotInstrumentMaster(SNAPSHOT),
            records=RECORDS,
            session_for=lambda _i, day: TradingSession("NSE", day, at(9, 15, day=day),
                                                       at(15, 30, day=day)),
            settings=settings(**changes),
            costs=costs,
            report_delay=timedelta(seconds=1),
            emit=self.events.append,
        )

    def order(
        self,
        side: Side = Side.BUY,
        lots: int = 1,
        *,
        name: str = "i1",
        limit: str | None = None,
        kind: OrderType | None = None,
        signal: datetime | None = None,
        exit_of: InstrumentId | None = None,
        instrument: InstrumentId = CE,
        tag: str | None = None,
    ) -> ResolvedOrder:
        signal = signal or at(10)
        order_type = kind or (OrderType.MARKET if limit is None else OrderType.LIMIT)
        spec = None
        if exit_of is None:
            spec = InstrumentSpec(
                underlying="NIFTY", kind=InstrumentKind.OPT, opt_type=OptionType.CE,
                expiry_rule="weekly_nearest", strike_rule=AtmOffset(0),
            )
        intent = OrderIntent(
            ts=signal, intent_id=name, strategy_id=StrategyId("s"), side=side, lots=lots,
            order_type=order_type, limit_price=None if limit is None else D(limit), spec=spec,
            instrument_id=exit_of,
        )
        return ResolvedOrder(
            ts=self.clock.now(), intent=intent, instrument_id=exit_of or instrument,
            quantity=lots * LOT, lot_size=LOT, client_tag=tag or order_tag(name),
        )

    def feed(self, *bars: BarEvent) -> None:
        for each in bars:
            self.clock.advance_to(max(each.end_ts + timedelta(seconds=1), self.clock.now()))
            self.broker.on_bar(each)

    def fills(self) -> list[FillEvent]:
        return [e for e in self.events if isinstance(e, FillEvent)]

    def statuses(self) -> list[OrderStatus]:
        return [e.status for e in self.events if isinstance(e, OrderUpdate)]


# --- The fill table -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "delay", "price", "minute"),
    [
        (Side.BUY, 0, "101", 0),
        (Side.SELL, 0, "99", 0),
        (Side.BUY, 1, "103", 1),
        (Side.SELL, 1, "101", 1),
    ],
)
def test_a_market_order_fills_at_the_next_open_with_slippage_against_it(
    side: Side, delay: int, price: str, minute: int
) -> None:
    rig = Rig(fill_delay_bars=delay)
    assert rig.broker.submit(rig.order(side)).accepted

    rig.feed(bar(at(10), "100"), bar(at(10, 1), "102"))

    [fill] = rig.fills()
    assert (fill.price, fill.ts, fill.quantity, fill.side) == (D(price), at(10, minute), LOT, side)
    assert rig.statuses() == [OrderStatus.SUBMITTED, OrderStatus.FILLED]
    assert rig.events[-2] is fill  # the fill comes before the FILLED update


def test_the_signal_bar_never_fills() -> None:
    rig = Rig()
    rig.broker.submit(rig.order())

    rig.broker.on_bar(bar(at(9, 59), "50"))

    assert rig.fills() == []


@pytest.mark.parametrize("delay", [0, 1])
@pytest.mark.parametrize(
    ("side", "o", "h", "lo", "price"),
    [
        (Side.BUY, "100", "101", "98", "99"),  # trades through: at the limit
        (Side.BUY, "97", "101", "96", "97"),  # opens better: at the open
        (Side.BUY, "100", "101", "99", None),  # only touches
        (Side.SELL, "98", "100", "97", "99"),
        (Side.SELL, "101", "102", "97", "101"),
        (Side.SELL, "98", "99", "97", None),
    ],
)
def test_a_limit_order_fills_only_on_a_trade_through(
    side: Side, o: str, h: str, lo: str, price: str | None, delay: int
) -> None:
    rig = Rig(fill_delay_bars=delay)
    rig.broker.submit(rig.order(side, limit="99"))
    skipped = [bar(at(10), "99")] * delay

    rig.feed(*skipped, bar(at(10, delay), o, h, lo, o))

    assert [f.price for f in rig.fills()] == ([] if price is None else [D(price)])


@pytest.mark.parametrize(("side", "price"), [(Side.BUY, "100.05"), (Side.SELL, "100.00")])
def test_a_price_is_rounded_to_the_tick_against_the_order(side: Side, price: str) -> None:
    rig = Rig(slippage_points={"OPT": "0"})
    rig.broker.submit(rig.order(side))

    rig.feed(bar(at(10), "100.02"))

    assert rig.fills()[0].price == D(price)


def test_slippage_never_takes_a_sell_below_one_tick() -> None:
    rig = Rig()
    rig.broker.submit(rig.order(Side.SELL))

    rig.feed(bar(at(10), "0.50"))

    assert rig.fills()[0].price == D("0.05")


def test_a_missing_minute_waits_for_the_next_bar() -> None:
    rig = Rig()
    rig.broker.submit(rig.order())

    rig.feed(bar(at(10, 1), "102"))

    assert rig.fills()[0].price == D("103")


def test_an_exit_still_open_at_the_close_is_cancelled_and_never_filled_later() -> None:
    rig = Rig()
    rig.broker.submit(rig.order(Side.SELL, exit_of=CE))

    rig.clock.advance_to(at(15, 30, 2))
    rig.feed(bar(at(9, 15, day=NEXT), "100"))

    assert rig.fills() == []
    assert rig.statuses() == [OrderStatus.SUBMITTED, OrderStatus.CANCELLED]
    assert dict(rig.broker.skipped_entries) == {}


def test_a_signal_on_the_last_bar_is_cancelled_at_once() -> None:
    rig = Rig(now=at(15, 30, 1))

    assert rig.broker.submit(rig.order(signal=at(15, 30))).accepted

    assert rig.statuses() == [OrderStatus.SUBMITTED, OrderStatus.CANCELLED]
    assert sum(rig.broker.skipped_entries.values()) == 1


# --- The entry wait -------------------------------------------------------------------------


def test_an_entry_with_no_fill_within_the_wait_is_cancelled_and_counted() -> None:
    rig = Rig()
    rig.broker.submit(rig.order())

    rig.clock.advance_to(at(10, 2, 2))
    rig.feed(bar(at(10, 2), "100"))

    assert rig.fills() == []
    assert rig.statuses() == [OrderStatus.SUBMITTED, OrderStatus.CANCELLED]
    assert dict(rig.broker.skipped_entries) == {"no fill within the entry wait": 1}


def test_an_entry_filled_at_the_last_minute_of_the_wait_is_not_cancelled() -> None:
    rig = Rig()
    rig.broker.submit(rig.order())

    rig.feed(bar(at(10, 1), "100"))
    rig.clock.advance_to(at(11))

    assert len(rig.fills()) == 1
    assert rig.statuses() == [OrderStatus.SUBMITTED, OrderStatus.FILLED]
    assert dict(rig.broker.skipped_entries) == {}


def test_an_exit_waits_beyond_the_entry_wait() -> None:
    rig = Rig()
    rig.broker.submit(rig.order(Side.SELL, exit_of=CE))

    rig.clock.advance_to(at(10, 30))
    rig.feed(bar(at(10, 30), "100"))

    assert len(rig.fills()) == 1


def test_a_delay_as_long_as_the_wait_is_refused() -> None:
    with pytest.raises(ValidationError):
        settings(fill_delay_bars=2)


@pytest.mark.parametrize(
    "changes",
    [{"capital": 1000.5}, {"slippage_points": {"OPT": 0.5}}, {"slippage_points": {"OPT": "-1"}}],
)
def test_money_in_the_settings_is_a_string_and_not_negative(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        settings(**changes)


# --- Refusals -------------------------------------------------------------------------------


def refused(rig: Rig, order: ResolvedOrder) -> str:
    ack = rig.broker.submit(order)
    assert not ack.accepted and ack.reason
    assert rig.statuses()[-1] is OrderStatus.REJECTED
    return ack.reason


@pytest.mark.parametrize(
    ("kwargs", "word"),
    [
        ({"tag": "A" * 21}, "tag"),
        ({"tag": "ABC-1"}, "tag"),
        ({"tag": "abc"}, "tag"),
        ({"kind": OrderType.STOP}, "STOP"),
        ({"limit": "99.02"}, "tick"),
        ({"lots": 28}, "freeze"),  # 28 x 65 = 1820
        ({"instrument": EQ}, "option"),
        ({"instrument": InstrumentId("NFO:MADEUP:OTHER")}, "instrument"),
    ],
)
def test_an_order_that_is_refused(kwargs: dict[str, Any], word: str) -> None:
    rig = Rig()

    assert word in refused(rig, rig.order(**kwargs))
    assert sum(rig.broker.skipped_entries.values()) == 1


def test_an_order_for_a_contract_with_no_price_is_refused() -> None:
    rig = Rig(market=Market())

    assert "price" in refused(rig, rig.order())


def test_an_underlying_with_no_freeze_quantity_is_refused() -> None:
    rig = Rig(freeze_quantity={"BANKNIFTY": 900})

    assert "freeze" in refused(rig, rig.order())


def test_a_day_the_cost_table_does_not_cover_is_refused() -> None:
    late = CostTable("made-up", (CostRow(date(2027, 1, 1), "made up", False, *(D(0),) * 7),))
    rig = Rig(costs=late)

    assert "cost" in refused(rig, rig.order())


def test_a_second_order_with_a_working_tag_is_refused() -> None:
    rig = Rig()
    rig.broker.submit(rig.order())

    assert "working" in refused(rig, rig.order())


def test_a_buy_needs_the_premium_in_the_capital_and_a_sell_does_not() -> None:
    rig = Rig(capital="6565")  # 65 x (100 + 1) = 6565

    assert rig.broker.submit(rig.order(name="a")).accepted
    assert "margin" in refused(rig, rig.order(name="b"))  # the first one is still working
    assert rig.broker.submit(rig.order(Side.SELL, name="c", instrument=PE)).accepted


def test_buying_back_a_short_needs_no_capital() -> None:
    rig = Rig(capital="1")
    rig.broker.submit(rig.order(Side.SELL, name="open"))
    rig.feed(bar(at(10), "100"))

    assert rig.broker.submit(rig.order(Side.BUY, name="close", exit_of=CE)).accepted


# --- Book, costs, changes -------------------------------------------------------------------


def test_the_costs_of_a_fill_are_its_fees_and_the_margin_follows() -> None:
    flat = CostTable(
        "made-up",
        (CostRow(date(2025, 1, 1), "made up", False, D("20"), *(D(0),) * 6),),
    )
    rig = Rig(costs=flat, capital="10000")
    rig.broker.submit(rig.order())

    rig.feed(bar(at(10), "100"))

    assert rig.fills()[0].fees == D("20")
    [position] = rig.broker.positions()
    assert (position.quantity, position.avg_price, position.realised_pnl) == (
        LOT, D("101"), D("-20"),
    )
    assert position.broker == BrokerName("simulated") and position.strategy_id is None
    margin = rig.broker.margin()
    assert (margin.used, margin.available) == (D("6565"), D("3415"))


def test_a_cancelled_order_does_not_fill_and_an_unknown_one_cannot_be_cancelled() -> None:
    rig = Rig()
    order_id = rig.broker.submit(rig.order()).broker_order_id
    assert order_id is not None

    assert rig.broker.cancel(order_id).accepted
    rig.feed(bar(at(10), "100"))

    assert rig.fills() == []
    assert not rig.broker.cancel(order_id).accepted
    assert not rig.broker.modify(order_id, quantity=LOT).accepted


def test_a_modified_limit_is_used_from_the_next_bar() -> None:
    rig = Rig()
    order_id = rig.broker.submit(rig.order(limit="90", exit_of=None)).broker_order_id
    assert order_id is not None

    assert rig.broker.modify(order_id, limit_price=D("99")).accepted
    rig.feed(bar(at(10), "100", "101", "98", "100"))

    assert rig.fills()[0].price == D("99")


def test_the_end_of_the_data_cancels_what_is_working() -> None:
    rig = Rig()
    rig.broker.submit(rig.order())

    rig.broker.end_of_data()

    assert rig.statuses() == [OrderStatus.SUBMITTED, OrderStatus.CANCELLED]
    assert sum(rig.broker.skipped_entries.values()) == 1


def test_two_runs_give_the_same_events() -> None:
    def run() -> list[OrderUpdate | FillEvent]:
        rig = Rig()
        rig.broker.submit(rig.order(name="a"))
        rig.broker.submit(rig.order(Side.SELL, name="b", limit="105", instrument=PE))
        rig.feed(bar(at(10), "100"), bar(at(10, 1), "104", "107", "103", "106", PE))
        return rig.events

    assert run() == run()


@pytest.mark.parametrize(
    ("opt_type", "spot", "value"),
    [
        (OptionType.CE, "112", "12"),
        (OptionType.CE, "90", "0"),
        (OptionType.PE, "90", "10"),
        (OptionType.PE, "112", "0"),
    ],
)
def test_intrinsic_value(opt_type: OptionType, spot: str, value: str) -> None:
    assert intrinsic_value(opt_type, D("100"), D(spot)) == D(value)


# --- In the engine, with the settle step ----------------------------------------------------


def engine_config(**simulator: Any) -> RunConfig:
    return RunConfig.model_validate(
        {
            "mode": "backtest",
            "feed": {"name": "replay"},
            "calendar_dir": str(ROOT / "config" / "calendars"),
            "resolver": {
                "spot_instruments": {"NIFTY": SPOT},
                "next_expiry_below_days": 0,
                "spot_max_age_seconds": 120,
            },
            "simulator": {
                "slippage_points": {"OPT": "1"},
                "capital": "1000000",
                "freeze_quantity": {"NIFTY": 1800},
                "costs_file": str(ROOT / "config" / "costs.yaml"),
                **simulator,
            },
        }
    )


def run_engine(bars: Sequence[BarEvent], *sides: Side, **kwargs: Any) -> Engine:
    """Buys or sells one lot of the CE and of the PE as the first spot bar closes."""

    def source(wanted: AbstractSet[InstrumentId]) -> Iterator[tuple[datetime, BarEvent]]:
        return iter([(b.end_ts, b) for b in bars])

    engine = build_engine(
        engine_config(),
        source=source,
        instruments=(SPOT, CE, PE),
        instrument_data=SNAPSHOT,
        first_bar_end=lambda _i, _d: None,
        **kwargs,
    )
    placed: list[str] = []

    def place(event: BarEvent) -> None:
        if placed or event.instrument_id != SPOT:
            return
        assert engine.broker is not None
        for instrument, side in zip((CE, PE), sides, strict=False):
            placed.append(instrument)
            intent = OrderIntent(
                ts=event.end_ts, intent_id=instrument, strategy_id=StrategyId("s"), side=side,
                lots=1,
                spec=InstrumentSpec(
                    underlying="NIFTY", kind=InstrumentKind.OPT, opt_type=OptionType.CE,
                    expiry_rule="weekly_nearest", strike_rule=AtmOffset(0),
                ),
            )
            assert engine.broker.submit(
                ResolvedOrder(
                    ts=engine.clock.now(), intent=intent, instrument_id=instrument,
                    quantity=LOT, lot_size=LOT, client_tag=order_tag(instrument),
                )
            ).accepted

    engine.bus.subscribe(BarEvent, place, critical=False)
    engine.start()
    return engine


def minute(start: datetime, spot: str, ce: str = "20", pe: str = "5") -> list[BarEvent]:
    return [
        bar(start, ce),
        bar(start, pe, instrument=PE),
        bar(start, spot, instrument=SPOT),
    ]


def expiry_day(spot_at_close: str) -> list[BarEvent]:
    return [
        *minute(at(9, 15), "100"),
        *minute(at(9, 16), "100"),
        *minute(at(15, 29), spot_at_close),
    ]


@pytest.mark.parametrize("later", [False, True])
def test_a_holding_is_settled_after_the_close_of_its_expiry(later: bool) -> None:
    bars = expiry_day("130") + (minute(at(9, 15, day=NEXT), "500") if later else [])

    engine = run_engine(bars, Side.BUY, Side.SELL)

    assert engine.status is RunStatus.FINISHED
    portfolio = engine.portfolio
    assert portfolio is not None and portfolio.positions() == ()
    assert engine.broker is not None and engine.broker.positions() == ()
    # CE bought at 21 (2026-01 rates: 20 + 0.48 SEBI 0.00 stamp 0 GST 3.68), settled at 30:
    # STT 0.125% x 1950 = 2.4375 -> 2, brokerage 20, GST 3.60.
    # PE sold at 4, settled at 0 for 20 + 3.60.
    entry_ce = D("20") + D("0.48") + D("3.69")
    entry_pe = D("20") + D("0.09") + D("3.62")
    expected = (
        (D("30") - D("21")) * LOT - entry_ce - D("25.60")
        + D("4") * LOT - entry_pe - D("23.60")
    )
    assert portfolio.realised_total() == expected
    assert engine.broker.realised == expected


def test_a_run_that_ends_before_the_close_settles_nothing() -> None:
    engine = run_engine(minute(at(9, 15), "100") + minute(at(9, 16), "100"), Side.BUY)

    assert engine.status is RunStatus.FINISHED
    assert engine.portfolio is not None
    assert [p.quantity for p in engine.portfolio.positions()] == [LOT]


def test_with_no_spot_bar_of_the_expiry_day_the_run_fails(tmp_path: Path) -> None:
    database = tmp_path / "fills.sqlite"
    run_engine(minute(at(9, 15), "100") + minute(at(9, 16), "100"), Side.BUY,
               fills_db=database, run_id="r1")

    # The run comes back after the expiry, and has no spot bar of that day to settle against.
    later = run_engine(minute(at(9, 15, day=NEXT), "100"), fills_db=database, run_id="r1")

    assert later.status is RunStatus.FAILED
    assert later.portfolio is not None
    assert [p.quantity for p in later.portfolio.positions()] == [LOT]


def test_a_restart_applies_the_fills_and_the_settlement(tmp_path: Path) -> None:
    database = tmp_path / "fills.sqlite"
    first = run_engine(expiry_day("130"), Side.BUY, fills_db=database, run_id="r1")
    second = run_engine(
        minute(at(9, 15, day=NEXT), "100"), fills_db=database, run_id="r1",
    )

    assert first.portfolio is not None and second.portfolio is not None
    assert second.portfolio.positions() == ()
    assert second.portfolio.realised_total() == first.portfolio.realised_total()
    assert second.broker is not None
    assert second.broker.realised == first.portfolio.realised_total()


def test_a_simulator_needs_instrument_data_and_a_cost_file() -> None:
    with pytest.raises(ProfileError):
        build_engine(engine_config())
    with pytest.raises(ProfileError):
        build_engine(
            engine_config(costs_file="missing.yaml"),
            source=lambda _w: iter(()), instruments=(SPOT,), instrument_data=SNAPSHOT,
            first_bar_end=lambda _i, _d: None,
        )
