"""The backtest report (card P5-6). Every price, cost, count and day is made up, and the expected
values are worked by hand.
"""

from __future__ import annotations

from collections.abc import Iterator
from collections.abc import Set as AbstractSet
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from tests.test_speed import FEW_STRIKES, bars, config, first_close, sessions, snapshot
from trading.app.engine import build_engine
from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent, FillEvent
from trading.core.types import (
    BrokerName,
    InstrumentId,
    Mode,
    OrderStatus,
    OrderType,
    Side,
    StrategyId,
)
from trading.reporting.backtest import (
    ReportError,
    RunNotes,
    RunRecords,
    load_records,
    write_report,
)
from trading.storage.sqlite import Settlement, SqliteFillStore, StoredOrder

D = Decimal
SIM = BrokerName("simulated")
S = StrategyId("supertrend")
CE = InstrumentId("NFO:MADEUP:CE")
PE = InstrumentId("NFO:MADEUP:PE")
DAY, NEXT = date(2025, 1, 6), date(2025, 1, 7)
NO_FILL = "no fill within the entry wait"


def at(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=EXCHANGE_TZ)


def fill(
    number: int, ts: datetime, side: Side, price: str, fees: str, instrument: InstrumentId = CE
) -> FillEvent:
    return FillEvent(
        ts=ts, fill_id=f"F{number}", order_id=f"O{number}", intent_id=f"intent-{number}",
        strategy_id=S, broker=SIM, instrument_id=instrument, side=side, quantity=65,
        price=D(price), fees=D(fees),
    )


def order(
    number: int, signal: datetime, side: Side, purpose: str,
    status: OrderStatus = OrderStatus.FILLED, reason: str | None = None,
    instrument: InstrumentId = CE,
) -> StoredOrder:
    return StoredOrder(
        client_tag=f"T{number}", intent_id=f"intent-{number}", intent_ts=signal, strategy_id=S,
        broker=SIM, instrument_id=instrument, side=side, order_type=OrderType.MARKET,
        limit_price=None, lots=1, quantity=65, lot_size=65, purpose=purpose, status=status,
        filled_qty=65 if status is OrderStatus.FILLED else 0, broker_order_id=f"O{number}",
        reason=reason, created=signal, updated=signal,
    )


def notes(**changes: Any) -> RunNotes:
    given: dict[str, Any] = {
        "run_id": "made-up-run", "slippage_points": D("0.5"), "fill_delay_bars": 0,
        "capital": D(100_000), "lot_size": 65, "days": (DAY, NEXT), "data_label": "made-up-data",
    }
    given.update(changes)
    return RunNotes(**given)


def records(**changes: Any) -> RunRecords:
    """A CE bought and sold for +650 less 70, and a PE bought that expires worthless."""
    return RunRecords(
        notes=notes(**changes),
        fills=(
            fill(1, at(10, 5), Side.BUY, "100", "30"),
            fill(2, at(11, 5), Side.SELL, "110", "40"),
            fill(3, at(10, 5, NEXT), Side.BUY, "20", "30", PE),
        ),
        settlements=(
            Settlement(
                ts=at(15, 30, NEXT), instrument_id=PE, broker=SIM, strategy_id=S, price=D(0),
                fees=D(20),
            ),
        ),
        orders=(
            order(1, at(10, 5), Side.BUY, "entry"),
            order(2, at(11, 5), Side.SELL, "exit"),
            order(3, at(10, 5, NEXT), Side.BUY, "entry", instrument=PE),
            order(4, at(12), Side.BUY, "entry", OrderStatus.CANCELLED, NO_FILL),
            order(5, at(13), Side.BUY, "entry", OrderStatus.REJECTED, "not enough margin"),
        ),
    )


def text(folder: Path, *cells: RunRecords) -> str:
    write_report(folder, cells)
    return (folder / "report.html").read_text(encoding="utf-8")


def row(html: str, label: str) -> list[str]:
    """The cells of the table row that starts with `label`."""
    found = [line for line in html.splitlines() if line.startswith(f"<tr><th>{label}</th>")]
    assert found, label
    return [c.split("</td>")[0] for c in found[0].split("<td>")[1:]]


def test_the_figures_agree_with_the_fills(tmp_path: Path) -> None:
    html = text(tmp_path, records())
    # 65*110 - 65*100 = 650, and 0 - 65*20 = -1300. Costs 30 + 40 and 30 + 20.
    assert row(html, "Trades closed") == ["2"]
    assert row(html, "PnL before costs (Rs)") == ["-650.00"]
    assert row(html, "Costs (Rs)") == ["120.00"]
    assert row(html, "PnL after costs (Rs)") == ["-770.00"]
    assert row(html, "Premium points per lot, before costs") == ["-10.0000"]
    assert row(html, "Premium points per lot, after costs") == ["-11.8462"]
    assert row(html, "Rupees at 65 units a lot, before costs") == ["-650.00"]
    assert row(html, "Rupees at 65 units a lot, after costs") == ["-770.00"]
    assert row(html, "Win rate, before costs") == ["50.00%"]
    assert row(html, "Win rate, after costs") == ["50.00%"]
    assert row(html, "Max drawdown, after costs (Rs)") == ["1350.00"]
    assert row(html, "Settlements at expiry") == ["1"]


def test_the_trade_log_shows_the_intent_the_contract_and_both_bars(tmp_path: Path) -> None:
    write_report(tmp_path, [records()])
    trades = pq.read_table(tmp_path / "trades.parquet").to_pylist()
    first, second = trades
    assert first["intent"] == "intent-1" and first["contract"] == CE
    assert first["signal_bar_end"] == at(10, 5) and first["fill_bar_start"] == at(10, 5)
    assert (first["entry_price"], first["exit_price"]) == (D(100), D(110))
    assert (first["slippage_points"], first["costs"]) == (D("0.5"), D(70))
    assert (first["pnl_before_costs"], first["pnl_after_costs"]) == (D(650), D(580))
    assert (first["closed_by"], second["closed_by"]) == ("exit", "settlement")
    assert second["exit_intent"] is None and second["exit_price"] == D(0)
    daily = pq.read_table(tmp_path / "daily.parquet").to_pylist()
    assert [(d["date"], d["pnl_after_costs"]) for d in daily] == [(DAY, D(580)), (NEXT, D(-1350))]


def test_every_label_and_count_appears(tmp_path: Path) -> None:
    html = text(
        tmp_path,
        records(
            skipped={"the ATM strike is more than 100 points from spot": 3},
            atm_not_nearest={D(50): 2, D(100): 1},
            unpriceable=frozenset({(CE, at(11, 5))}),
            untestable_days=(DAY,),
            disabled=("other",),
            failed="a strategy was disabled",
            holdout_included=True,
        ),
    )
    for label in (
        "APPROXIMATE",
        "Research only",
        "Fills are assumed from 1m bars",
        "premium points (the option's price) per side, not index points",
        "assumptions",
        "65 units a lot for every expiry",
        "2026 holdout",
        "FAILED: a strategy was disabled",
        "Disabled strategies: other",
        "intrinsic value from the stored spot",
        "A run restarted after an expiry",
        "exercise STT is unchecked",
        "More than 1% of the exits were unpriceable",
        "made-up-data",
    ):
        assert label in html, label
    assert row(html, "Skipped: no fill within the entry wait") == ["1"]
    assert row(html, "Skipped: not enough margin") == ["1"]
    assert row(html, "Skipped: the ATM strike is more than 100 points from spot") == ["3"]
    assert row(html, "ATM not the nearest listed strike, 50 points") == ["2"]
    assert row(html, "ATM not the nearest listed strike, 100 points") == ["1"]
    assert row(html, "Unpriceable exits") == ["1"]
    assert row(html, "PnL after costs without unpriceable trades (Rs)") == ["-1350.00"]
    assert row(html, "Days the expiry-day rule could not be tested") == ["1"]


def test_a_run_without_trades(tmp_path: Path) -> None:
    html = text(tmp_path, RunRecords(notes=notes(), fills=(), settlements=(), orders=()))
    assert row(html, "Trades closed") == ["0"]
    assert row(html, "Win rate, after costs") == ["n/a"]
    assert row(html, "Sharpe, after costs") == ["n/a"]
    assert row(html, "Premium points per lot, after costs") == ["0.0000"]
    # Counts the runner did not take are not shown as zero.
    assert row(html, "Unpriceable exits") == ["not recorded"]
    assert row(html, "ATM not the nearest listed strike") == ["not recorded"]


def test_a_position_left_open_is_listed_and_not_counted(tmp_path: Path) -> None:
    left = replace(records(), settlements=())
    html = text(tmp_path, left)
    assert row(html, "Trades closed") == ["1"]
    assert row(html, "Positions still open at the end (not in any figure)") == ["1"]


def test_the_grid_is_side_by_side_in_order(tmp_path: Path) -> None:
    cells = [
        records(run_id="b", slippage_points=D(2), fill_delay_bars=1),
        records(run_id="a", slippage_points=D("0.5")),
    ]
    html = text(tmp_path, *cells)
    assert row(html, "Slippage (premium points a side)") == ["0.5", "2"]
    assert row(html, "Fill delay (1m bars)") == ["0", "1"]
    assert row(html, "Run id") == ["a", "b"]
    assert row(html, "Skipped: no fill within the entry wait") == ["1", "1"]


def test_two_builds_are_equal_apart_from_the_run_id(tmp_path: Path) -> None:
    first = text(tmp_path / "1", records(run_id="run-one"))
    again = text(tmp_path / "2", records(run_id="run-one"))
    other = text(tmp_path / "3", records(run_id="run-two"))
    assert first == again
    assert other.replace("run-two", "run-one") == first
    for name in ("report.html", "trades.parquet", "daily.parquet"):
        assert (tmp_path / "1" / name).read_bytes() == (tmp_path / "2" / name).read_bytes()


def test_text_from_records_is_escaped(tmp_path: Path) -> None:
    html = text(tmp_path, records(skipped={"<b> & co": 1}))
    assert "<b> & co" not in html and "&lt;b&gt; &amp; co" in html


@pytest.mark.parametrize(
    "cells",
    [
        [],
        [records(run_id="a"), records(run_id="b")],  # the same cell of the grid twice
        [records(), records(slippage_points=D(1), capital=D(5))],
    ],
)
def test_cells_that_cannot_be_compared_are_refused(
    tmp_path: Path, cells: list[RunRecords]
) -> None:
    with pytest.raises(ReportError):
        write_report(tmp_path, cells)


def test_the_records_of_a_run_are_read_from_its_database(tmp_path: Path) -> None:
    path = tmp_path / "fills.db"
    made = records()
    store = SqliteFillStore(path, Mode.BACKTEST, "made-up-run", per_run=True)
    for each in made.fills:
        store.add_fill(each)
    for settlement in made.settlements:
        store.add_settlement(settlement)
    for stored in made.orders:
        store.save_order(stored)
    loaded = load_records(path, notes())
    assert loaded.fills == made.fills
    assert loaded.settlements == made.settlements
    assert loaded.orders == made.orders
    other = load_records(path, notes(run_id="another"))
    assert (other.fills, other.settlements, other.orders) == ((), (), ())


def test_a_missing_database_is_refused_and_not_made(tmp_path: Path) -> None:
    with pytest.raises(ReportError):
        load_records(tmp_path / "none.db", notes())
    assert not (tmp_path / "none.db").exists()


def test_a_report_of_a_run_of_the_engine_agrees_with_its_fills(tmp_path: Path) -> None:
    days = sessions(1, FEW_STRIKES)

    def source(wanted: AbstractSet[InstrumentId]) -> Iterator[tuple[datetime, BarEvent]]:
        return bars(days)

    engine = build_engine(
        config(),
        source=source,
        instruments=tuple(contract[0] for contract in days[0][1]),
        instrument_data=snapshot(days[0][1], days[0][0].open),
        first_bar_end=lambda _instrument, day: first_close(day),
        fills_db=tmp_path / "fills.db",
        run_id="engine-run",
    )
    fills: list[FillEvent] = []
    engine.bus.subscribe(FillEvent, fills.append, critical=False)
    engine.start()
    assert len(fills) >= 2 and len(fills) % 2 == 0  # all closed by 15:15

    day = days[0][0].open.date()
    loaded = load_records(tmp_path / "fills.db", notes(run_id="engine-run", days=(day,)))
    html = text(tmp_path, loaded)
    money = sum(
        (f.price * f.quantity * (1 if f.side is Side.SELL else -1) - f.fees for f in fills), D(0)
    )
    assert row(html, "Trades closed") == [str(len(fills) // 2)]
    assert row(html, "PnL after costs (Rs)") == [f"{money:.2f}"]
    trades = pq.read_table(tmp_path / "trades.parquet").to_pylist()
    # Each fill was matched with its order: the intent and the signal bar come from it.
    assert all(t["signal_bar_end"] <= t["fill_bar_start"] for t in trades)
    assert all(t["intent"].startswith("supertrend-nifty|") for t in trades)
