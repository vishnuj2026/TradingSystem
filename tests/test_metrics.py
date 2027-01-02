"""Report metrics (card P5-6). Every price, cost and day is made up; expected values are worked by
hand.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest

from trading.core.clock import EXCHANGE_TZ
from trading.core.events import FillEvent
from trading.core.types import BrokerName, InstrumentId, Side, StrategyId
from trading.reporting.metrics import Trade, build_trades, by_period, summary
from trading.storage.sqlite import Settlement

D = Decimal
SIM = BrokerName("simulated")
S = StrategyId("s")
CE, PE = InstrumentId("NFO:MADEUP:CE"), InstrumentId("NFO:MADEUP:PE")
DAYS = (date(2025, 1, 6), date(2025, 1, 7), date(2025, 1, 8), date(2025, 2, 3))


def at(hour: int, minute: int = 0, day: date = DAYS[0]) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=EXCHANGE_TZ)


def fill(
    number: int, ts: datetime, side: Side, quantity: int, price: str, fees: str = "0",
    instrument: InstrumentId = CE,
) -> FillEvent:
    return FillEvent(
        ts=ts, fill_id=f"F{number}", order_id=f"O{number}", intent_id=f"I{number}",
        strategy_id=S, broker=SIM, instrument_id=instrument, side=side, quantity=quantity,
        price=D(price), fees=D(fees),
    )


def one(trades: tuple[Trade, ...]) -> Trade:
    assert len(trades) == 1
    return trades[0]


def test_a_round_trip_before_and_after_costs() -> None:
    closed, still_open = build_trades(
        [fill(1, at(10), Side.BUY, 65, "100", "30"), fill(2, at(11), Side.SELL, 65, "110", "40")],
        [],
    )
    trade = one(closed)
    assert not still_open
    assert (trade.gross, trade.costs, trade.net) == (D(650), D(70), D(580))
    assert trade.units == 65
    assert trade.points(trade.gross) == D(10)
    assert trade.points(trade.net) == D(580) / 65
    assert (trade.entry_price, trade.exit_price) == (D(100), D(110))
    assert (trade.opened, trade.closed, trade.how_closed) == (at(10), at(11), "order")


def test_an_entry_in_two_slices_is_one_trade_at_the_average_price() -> None:
    closed, _ = build_trades(
        [
            fill(1, at(10), Side.BUY, 65, "100"),
            fill(2, at(10), Side.BUY, 65, "102"),
            fill(3, at(11), Side.SELL, 130, "105"),
        ],
        [],
    )
    trade = one(closed)
    assert (trade.entry_price, trade.gross, trade.units) == (D(101), D(520), 130)
    assert trade.points(trade.gross) == D(4)


def test_a_settlement_closes_a_trade_and_may_be_at_zero() -> None:
    settled = Settlement(
        ts=at(15, 30), instrument_id=CE, broker=SIM, strategy_id=S, price=D(0), fees=D(20)
    )
    closed, still_open = build_trades([fill(1, at(10), Side.BUY, 65, "50", "30")], [settled])
    trade = one(closed)
    assert not still_open
    assert (trade.gross, trade.net, trade.how_closed) == (D(-3250), D(-3300), "settlement")
    assert trade.exit_price == D(0)


def test_what_is_not_closed_is_apart_and_has_no_result() -> None:
    closed, still_open = build_trades([fill(1, at(10), Side.BUY, 65, "50")], [])
    assert not closed
    assert one(still_open).closed is None


def test_a_fill_through_zero_ends_one_trade_and_starts_another() -> None:
    closed, still_open = build_trades(
        [
            fill(1, at(10), Side.BUY, 65, "100", "10"),
            fill(2, at(11), Side.SELL, 130, "110", "20"),
            fill(3, at(12), Side.BUY, 65, "105", "10"),
        ],
        [],
    )
    assert not still_open
    assert [(t.side, t.gross, t.costs) for t in closed] == [
        (Side.BUY, D(650), D(20)),
        (Side.SELL, D(325), D(20)),
    ]


def test_contracts_are_kept_apart() -> None:
    closed, _ = build_trades(
        [
            fill(1, at(10), Side.BUY, 65, "100"),
            fill(2, at(10), Side.BUY, 65, "80", instrument=PE),
            fill(3, at(11), Side.SELL, 65, "90", instrument=PE),
            fill(4, at(12), Side.SELL, 65, "120"),
        ],
        [],
    )
    assert [(t.instrument_id, t.gross) for t in closed] == [(PE, D(650)), (CE, D(1300))]


def test_the_ratios_of_a_mixed_run() -> None:
    result = summary([D(1000), D(-500), D(0), D(1500)], D(100_000))
    assert result.total == D(2000)
    assert result.sharpe is not None and result.sortino is not None
    assert result.sharpe.quantize(D("0.0001")) == D("8.6948")
    assert result.sortino.quantize(D("0.0001")) == D("31.7490")
    assert result.equity == (D(101_000), D(100_500), D(100_500), D(102_000))
    assert result.drawdown == (D(0), D(500), D(500), D(0))
    assert result.max_drawdown == D(500)
    assert result.max_drawdown_percent.quantize(D("0.0001")) == D("0.4950")


def test_a_run_of_losses_only() -> None:
    result = summary([D(-100), D(-200)], D(100_000))
    assert result.sharpe is not None and result.sortino is not None
    assert result.sharpe.quantize(D("0.01")) == D("-33.67")
    assert result.sortino.quantize(D("0.01")) == D("-15.06")
    assert (result.max_drawdown, result.max_drawdown_percent) == (D(300), D("0.3"))


@pytest.mark.parametrize("daily", [[], [D(0)], [D(0), D(0)], [D(500), D(500)]])
def test_a_ratio_with_nothing_to_divide_by_is_not_given(daily: list[Decimal]) -> None:
    result = summary(daily, D(100_000))
    assert result.sharpe is None and result.sortino is None
    assert result.max_drawdown == D(0)


def test_results_by_day_month_and_year() -> None:
    daily = dict(zip(DAYS, (D(100), D(-40), D(0), D(25)), strict=True))
    assert by_period(daily, "%Y-%m") == {"2025-01": D(60), "2025-02": D(25)}
    assert by_period(daily, "%Y") == {"2025": D(85)}
