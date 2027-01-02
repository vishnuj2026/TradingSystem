"""The cost table (task card P5-4, decision 115). The trades are made up; the expected values are
worked by hand from docs/cost-table-nifty-options.md.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from trading.core.types import Side
from trading.execution.brokers.costs import CostError, load_costs

D = Decimal
COSTS = Path(__file__).parents[1] / "config" / "costs.yaml"
APRIL = date(2026, 4, 1)


def test_the_rows_are_dated_and_only_those_from_april_2026_are_verified() -> None:
    table = load_costs(COSTS)

    assert [(r.from_date, r.verified) for r in table.rows] == [
        (date(2021, 1, 1), False),
        (date(2023, 4, 1), False),
        (date(2024, 10, 1), False),
        (date(2026, 3, 1), False),
        (date(2026, 4, 1), True),
    ]
    assert all(r.source for r in table.rows)
    assert table.version == "2027-01-02"


@pytest.mark.parametrize(
    ("day", "side", "price", "total"),
    [
        # 65 units at 100: premium 6500.
        (date(2021, 1, 1), Side.BUY, "100", "27.68"),
        (date(2021, 1, 1), Side.SELL, "100", "30.68"),  # STT 3.25 -> 3
        (APRIL, Side.BUY, "100", "26.34"),  # stamp 0.195 -> 0
        (APRIL, Side.SELL, "100", "36.34"),  # STT 9.75 -> 10
        # Premium 65000: halves go up.
        (APRIL, Side.BUY, "1000", "52.93"),  # SEBI 0.065 -> 0.07, stamp 1.95 -> 2
        (APRIL, Side.SELL, "1000", "148.93"),  # STT 97.5 -> 98
    ],
)
def test_a_trade_costs_what_was_worked_by_hand(
    day: date, side: Side, price: str, total: str
) -> None:
    assert load_costs(COSTS).trade(day, side, D(price), 65).total == D(total)


def test_the_lines_of_a_sell() -> None:
    got = load_costs(COSTS).trade(APRIL, Side.SELL, D("100"), 65)

    assert (got.brokerage, got.stt, got.exchange, got.sebi, got.stamp, got.gst) == (
        D("20"), D("10"), D("2.31"), D("0.01"), D("0"), D("4.02"),
    )


@pytest.mark.parametrize(
    ("day", "intrinsic", "units", "total"),
    [
        (date(2026, 3, 31), "100", 65, "31.60"),  # STT 8.125 -> 8, brokerage 20, GST 3.60
        (APRIL, "100", 65, "33.60"),  # STT 9.75 -> 10
        (APRIL, "100", -65, "23.60"),  # a short pays no exercise STT
        (APRIL, "0", 65, "23.60"),  # nothing is exercised
    ],
)
def test_settlement_charges(day: date, intrinsic: str, units: int, total: str) -> None:
    assert load_costs(COSTS).settlement(day, D(intrinsic), units).total == D(total)


def test_the_march_2026_row_says_that_no_contract_note_is_dated_in_it() -> None:
    rows = yaml.safe_load(COSTS.read_text(encoding="utf-8"))["rows"]
    [march] = [row for row in rows if row["from"] == date(2026, 3, 1)]

    assert "NSE circular" in march["source"] and "only" in march["source"]
    assert "April and October 2026" in march["source"]


def test_a_date_before_the_first_row_is_refused() -> None:
    table = load_costs(COSTS)

    with pytest.raises(CostError):
        table.trade(date(2020, 12, 31), Side.BUY, D("100"), 65)
    with pytest.raises(CostError):
        table.settlement(date(2020, 12, 31), D("1"), 65)


@pytest.mark.parametrize("broken", ["float", "order", "missing", "empty", "unreadable"])
def test_a_bad_file_is_refused(broken: str, tmp_path: Path) -> None:
    data = yaml.safe_load(COSTS.read_text(encoding="utf-8"))
    if broken == "float":
        data["rows"][0]["stt_sell_percent"] = 0.05
    elif broken == "order":
        data["rows"].reverse()
    elif broken == "missing":
        del data["rows"][0]["source"]
    elif broken == "empty":
        data["rows"] = []
    path = tmp_path / "costs.yaml"
    path.write_text(":\n:" if broken == "unreadable" else yaml.safe_dump(data), encoding="utf-8")

    with pytest.raises(CostError):
        load_costs(path)
