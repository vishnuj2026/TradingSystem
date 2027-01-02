"""The cost of a trade and of a settlement (card P5-4, decision 115).

From a dated table of rates (config/costs.yaml). STT and stamp duty are rounded to whole rupees
and the other lines to paise, halves up; GST is worked on the rounded lines. A contract note adds
up a day's trades before it rounds, so this can differ from one by a rupee or so.

Only NSE index options are covered.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

import yaml

from trading.core.errors import SafeMessageError
from trading.core.types import Side

_PAISA = Decimal("0.01")
_RUPEE = Decimal(1)
_HUNDRED = Decimal(100)
_CRORE = Decimal(10_000_000)
_ZERO = Decimal(0)

# In the order of the fields of CostRow.
_RATES = (
    "brokerage_per_order",
    "stt_sell_percent",
    "exchange_percent",
    "sebi_per_crore",
    "stamp_buy_percent",
    "gst_percent",
    "exercise_stt_percent",
)


class CostError(SafeMessageError):
    """The cost table cannot be used, or does not cover a day."""


@dataclass(frozen=True, slots=True)
class CostRow:
    from_date: date
    source: str
    verified: bool
    brokerage: Decimal
    stt_sell_percent: Decimal
    exchange_percent: Decimal
    sebi_per_crore: Decimal
    stamp_buy_percent: Decimal
    gst_percent: Decimal
    exercise_stt_percent: Decimal


@dataclass(frozen=True, slots=True)
class Costs:
    brokerage: Decimal = _ZERO
    stt: Decimal = _ZERO
    exchange: Decimal = _ZERO
    sebi: Decimal = _ZERO
    stamp: Decimal = _ZERO
    gst: Decimal = _ZERO

    @property
    def total(self) -> Decimal:
        return self.brokerage + self.stt + self.exchange + self.sebi + self.stamp + self.gst


@dataclass(frozen=True, slots=True)
class CostTable:
    version: str
    rows: Sequence[CostRow]  # by from_date, ascending

    def row(self, day: date) -> CostRow:
        found = None
        for each in self.rows:
            if each.from_date <= day:
                found = each
        if found is None:
            raise CostError("the cost table does not cover the day")
        return found

    def trade(self, day: date, side: Side, price: Decimal, quantity: int) -> Costs:
        """One executed order. `quantity` is in units."""
        row = self.row(day)
        value = price * quantity
        exchange = _paise(value * row.exchange_percent / _HUNDRED)
        sebi = _paise(value * row.sebi_per_crore / _CRORE)
        return Costs(
            brokerage=row.brokerage,
            stt=_rupees(value * row.stt_sell_percent / _HUNDRED) if side is Side.SELL else _ZERO,
            exchange=exchange,
            sebi=sebi,
            stamp=_rupees(value * row.stamp_buy_percent / _HUNDRED) if side is Side.BUY else _ZERO,
            gst=_paise((row.brokerage + exchange + sebi) * row.gst_percent / _HUNDRED),
        )

    def settlement(self, day: date, intrinsic: Decimal, quantity: int) -> Costs:
        """An option at its expiry: `quantity` is signed, positive for bought. Brokerage is paid
        whether or not it is exercised; STT only by a buyer, on the intrinsic value.
        """
        row = self.row(day)
        stt = _ZERO
        if quantity > 0:
            stt = _rupees(intrinsic * quantity * row.exercise_stt_percent / _HUNDRED)
        return Costs(
            brokerage=row.brokerage,
            stt=stt,
            gst=_paise(row.brokerage * row.gst_percent / _HUNDRED),
        )


def load_costs(path: Path) -> CostTable:
    problem = ""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        rows = tuple(_row(each) for each in data["rows"])
        version = data["version"]
        dates = [r.from_date for r in rows]
        if not rows or not isinstance(version, str) or dates != sorted(set(dates)):
            raise ValueError
    except (OSError, UnicodeError, yaml.YAMLError):
        problem = "cannot be read"
    except (KeyError, TypeError, ValueError, InvalidOperation):
        problem = "is not a table of dated rows with every rate a string"
    if problem:
        raise CostError(f"the cost file {problem}")
    return CostTable(version, rows)


def _row(data: dict[str, object]) -> CostRow:
    from_date, source, verified = data["from"], data["source"], data["verified"]
    rates = [data[name] for name in _RATES]
    if type(from_date) is not date or not isinstance(source, str) or not source:
        raise ValueError
    if not isinstance(verified, bool) or not all(isinstance(r, str) for r in rates):
        raise ValueError
    values = [Decimal(str(r)) for r in rates]
    if not all(v.is_finite() and v >= 0 for v in values):
        raise ValueError
    return CostRow(from_date, source, verified, *values)


def _paise(amount: Decimal) -> Decimal:
    return amount.quantize(_PAISA, ROUND_HALF_UP)


def _rupees(amount: Decimal) -> Decimal:
    return amount.quantize(_RUPEE, ROUND_HALF_UP)
