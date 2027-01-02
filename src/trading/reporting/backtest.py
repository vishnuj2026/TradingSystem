"""The report of a backtest (card P5-6): HTML and Parquet under the folder it is given.

One report holds one or more cells of the slippage and fill-delay grid, each the stored records of
one run with what the runner counted and the database does not hold. The same records give the same
bytes: nothing of the report is read from a clock, and everything is put in a fixed order.

The report holds prices. It stays under data/ and is never committed.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from html import escape
from pathlib import Path

from trading.core.events import FillEvent
from trading.core.types import InstrumentId, Mode, OrderStatus
from trading.reporting.metrics import (
    TRADING_DAYS_A_YEAR,
    Summary,
    Trade,
    build_trades,
    by_period,
    summary,
)
from trading.storage.parquet import write_table
from trading.storage.sqlite import Settlement, SqliteFillStore, StoredOrder

_ZERO = Decimal(0)
_PLACES = Decimal("1E-10")
_UNPRICEABLE_LIMIT = Decimal("0.01")  # decision 99
_NOT_RECORDED = "not recorded"


class ReportError(Exception):
    """The report cannot be made from what was given."""


@dataclass(frozen=True)
class RunNotes:
    """What the runner knows of one run. A count left as None was not taken, and the report says
    so: it is not shown as zero.
    """

    run_id: str
    slippage_points: Decimal  # premium points a side
    fill_delay_bars: int
    capital: Decimal
    lot_size: int  # units of a lot, for the rupee column
    days: tuple[date, ...]  # every session replayed
    data_label: str
    skipped: Mapping[str, int] | None = None  # entries that never became an order, by reason
    atm_not_nearest: Mapping[Decimal, int] | None = None  # entries, by distance in index points
    unpriceable: frozenset[tuple[InstrumentId, datetime]] | None = None  # exit contract and time
    untestable_days: tuple[date, ...] | None = None  # for the expiry-day rule
    disabled: tuple[str, ...] = ()
    failed: str | None = None
    holdout_included: bool = False


@dataclass(frozen=True)
class RunRecords:
    notes: RunNotes
    fills: tuple[FillEvent, ...]
    settlements: tuple[Settlement, ...]
    orders: tuple[StoredOrder, ...]


def load_records(fills_db: Path, notes: RunNotes) -> RunRecords:
    """What a backtest stored under this run id."""
    if not fills_db.is_file():
        raise ReportError(f"no database of fills: {fills_db.name}")
    store = SqliteFillStore(fills_db, Mode.BACKTEST, notes.run_id, per_run=True)
    return RunRecords(
        notes=notes,
        fills=tuple(store.fills()),
        settlements=tuple(store.settlements()),
        orders=tuple(store.orders()),
    )


@dataclass(frozen=True)
class _Cell:
    records: RunRecords
    closed: tuple[Trade, ...]
    still_open: tuple[Trade, ...]
    before: Mapping[date, Decimal]  # PnL by day of closing, before costs
    after: Mapping[date, Decimal]
    summary_before: Summary
    summary_after: Summary
    skipped: Mapping[str, int]

    @property
    def notes(self) -> RunNotes:
        return self.records.notes


def _cell(records: RunRecords) -> _Cell:
    notes = records.notes
    closed, still_open = build_trades(records.fills, records.settlements)
    before = dict.fromkeys(notes.days, _ZERO)
    after = dict.fromkeys(notes.days, _ZERO)
    for trade in closed:
        assert trade.closed is not None
        day = trade.closed.date()
        before[day] = before.get(day, _ZERO) + trade.gross
        after[day] = after.get(day, _ZERO) + trade.net
    skipped = Counter(notes.skipped or {})
    skipped.update(
        order.reason or "no reason stored"
        for order in records.orders
        if order.purpose == "entry"
        and order.status in (OrderStatus.REJECTED, OrderStatus.CANCELLED)
        and order.filled_qty == 0
    )
    return _Cell(
        records=records,
        closed=closed,
        still_open=still_open,
        before=before,
        after=after,
        summary_before=summary([before[d] for d in sorted(before)], notes.capital),
        summary_after=summary([after[d] for d in sorted(after)], notes.capital),
        skipped=skipped,
    )


# --- Text -----------------------------------------------------------------------------------


def _money(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def _points(value: Decimal) -> str:
    return f"{value:.4f}"


def _percent(part: int, whole: int) -> str:
    return "n/a" if not whole else f"{Decimal(part) * 100 / whole:.2f}%"


def _total_points(trades: Sequence[Trade], amount: Callable[[Trade], Decimal]) -> Decimal:
    return sum((t.points(amount(t)) for t in trades), _ZERO)


def _unpriceable(cell: _Cell) -> list[Trade]:
    marked = cell.notes.unpriceable or frozenset()
    return [t for t in cell.closed if (t.instrument_id, t.closed) in marked]


_Rows = list[tuple[str, list[str]]]
_Column = Callable[[_Cell], str]


def _gross(trade: Trade) -> Decimal:
    return trade.gross


def _net(trade: Trade) -> Decimal:
    return trade.net


def _result_columns(
    lot: int, costs: str, amount: Callable[[Trade], Decimal]
) -> list[tuple[str, _Column]]:
    """The two units of the result, before or after costs."""
    return [
        (
            f"Premium points per lot, {costs} costs",
            lambda c: _points(_total_points(c.closed, amount)),
        ),
        (
            f"Rupees at {lot} units a lot, {costs} costs",
            lambda c: _money(_total_points(c.closed, amount) * lot),
        ),
    ]


def _ratio_columns(
    costs: str, amount: Callable[[Trade], Decimal], of: Callable[[_Cell], Summary]
) -> list[tuple[str, _Column]]:
    return [
        (
            f"Win rate, {costs} costs",
            lambda c: _percent(sum(amount(t) > 0 for t in c.closed), len(c.closed)),
        ),
        (f"Sharpe, {costs} costs", lambda c: _money(of(c).sharpe)),
        (f"Sortino, {costs} costs", lambda c: _money(of(c).sortino)),
        (f"Max drawdown, {costs} costs (Rs)", lambda c: _money(of(c).max_drawdown)),
        (
            f"Max drawdown, {costs} costs (% of peak)",
            lambda c: _money(of(c).max_drawdown_percent),
        ),
    ]


def _summary_rows(cells: Sequence[_Cell]) -> _Rows:
    lot = cells[0].notes.lot_size
    columns: list[tuple[str, _Column]] = [
        ("Run id", lambda c: c.notes.run_id),
        ("Slippage (premium points a side)", lambda c: str(c.notes.slippage_points)),
        ("Fill delay (1m bars)", lambda c: str(c.notes.fill_delay_bars)),
        ("Trades closed", lambda c: str(len(c.closed))),
        (
            "Positions still open at the end (not in any figure)",
            lambda c: str(len(c.still_open)),
        ),
        *_result_columns(lot, "before", _gross),
        *_result_columns(lot, "after", _net),
        ("PnL before costs (Rs)", lambda c: _money(c.summary_before.total)),
        ("Costs (Rs)", lambda c: _money(sum((t.costs for t in c.closed), _ZERO))),
        ("PnL after costs (Rs)", lambda c: _money(c.summary_after.total)),
        *_ratio_columns("before", _gross, lambda c: c.summary_before),
        *_ratio_columns("after", _net, lambda c: c.summary_after),
    ]
    return [(label, [value(cell) for cell in cells]) for label, value in columns]


def _skip_column(reason: str) -> _Column:
    return lambda c: str(c.skipped.get(reason, 0))


def _atm_column(distance: Decimal) -> _Column:
    return lambda c: (
        _NOT_RECORDED
        if c.notes.atm_not_nearest is None
        else str(c.notes.atm_not_nearest.get(distance, 0))
    )


def _count_rows(cells: Sequence[_Cell]) -> _Rows:
    reasons = sorted({reason for cell in cells for reason in cell.skipped})
    distances = sorted({d for cell in cells for d in cell.notes.atm_not_nearest or {}})
    atm: list[tuple[str, _Column]] = [
        (f"ATM not the nearest listed strike, {d} points", _atm_column(d)) for d in distances
    ]
    if not atm:
        atm = [
            (
                "ATM not the nearest listed strike",
                lambda c: _NOT_RECORDED if c.notes.atm_not_nearest is None else "0",
            )
        ]
    columns: list[tuple[str, _Column]] = [
        ("Settlements at expiry", lambda c: str(len(c.records.settlements))),
        *((f"Skipped: {reason}", _skip_column(reason)) for reason in reasons),
        (
            "Skipped before becoming an order",
            lambda c: (
                _NOT_RECORDED if c.notes.skipped is None else str(sum(c.notes.skipped.values()))
            ),
        ),
        *atm,
        (
            "Unpriceable exits",
            lambda c: _NOT_RECORDED if c.notes.unpriceable is None else str(len(_unpriceable(c))),
        ),
        (
            "PnL after costs without unpriceable trades (Rs)",
            lambda c: (
                _NOT_RECORDED
                if c.notes.unpriceable is None
                else _money(c.summary_after.total - sum((t.net for t in _unpriceable(c)), _ZERO))
            ),
        ),
        (
            "Days the expiry-day rule could not be tested",
            lambda c: (
                _NOT_RECORDED
                if c.notes.untestable_days is None
                else str(len(c.notes.untestable_days))
            ),
        ),
    ]
    return [(label, [value(cell) for cell in cells]) for label, value in columns]


def _text(value: str) -> str:
    """For element content only: quotes are left."""
    return escape(value, quote=False)


def _table(head: Sequence[str], rows: Sequence[tuple[str, Sequence[str]]]) -> list[str]:
    """One row a line."""
    lines = ["<table>", "<tr>" + "".join(f"<th>{_text(h)}</th>" for h in head) + "</tr>"]
    for label, values in rows:
        cells = "".join(f"<td>{_text(value)}</td>" for value in values)
        lines.append(f"<tr><th>{_text(label)}</th>{cells}</tr>")
    return [*lines, "</table>"]


def _chart(title: str, values: Sequence[Decimal]) -> list[str]:
    """A line over the sessions, drawn in the page: no script and no library."""
    if len(values) < 2:
        return []
    width, height = 800, 200
    low, high = min(values), max(values)
    span = high - low or Decimal(1)
    step = Decimal(width) / (len(values) - 1)
    points = " ".join(
        f"{i * step:.1f},{height - (value - low) * height / span:.1f}"
        for i, value in enumerate(values)
    )
    return [
        f"<h3>{_text(title)}</h3>",
        f"<p>lowest {_money(low)}, highest {_money(high)}</p>",
        f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}">'
        f'<polyline fill="none" stroke="currentColor" points="{points}"/></svg>',
    ]


def _warnings(cells: Sequence[_Cell]) -> list[str]:
    found: list[str] = []
    for cell in cells:
        notes = cell.notes
        name = f"slippage {notes.slippage_points}, delay {notes.fill_delay_bars}"
        if notes.failed is not None:
            found.append(f"FAILED: {notes.failed} ({name})")
        if notes.disabled:
            found.append(f"Disabled strategies: {', '.join(notes.disabled)} ({name})")
        unpriceable = len(_unpriceable(cell))
        if cell.closed and Decimal(unpriceable) / len(cell.closed) > _UNPRICEABLE_LIMIT:
            found.append(f"More than 1% of the exits were unpriceable ({name})")
    return found


def _labels(notes: RunNotes) -> list[str]:
    return [
        "APPROXIMATE: a backtest on stored 1m bars, not a record of what would have traded.",
        "Research only: the option history is of unknown provenance and terms.",
        f"Data: {notes.data_label}.",
        "Fills are assumed from 1m bars; no order book or queue is modelled.",
        "Slippage and fill delay are assumptions. Slippage is in premium points (the option's"
        " price) per side, not index points.",
        f"Rupees at {notes.lot_size} units a lot for every expiry: a research assumption, not"
        " the lot size of each date.",
        "PnL is counted on the day a trade closes; an open position is not marked daily.",
        f"Ratios are annualised over {TRADING_DAYS_A_YEAR} days on a starting capital of"
        f" Rs {_money(notes.capital)}, with no risk-free rate.",
        "An exit with no price is closed at intrinsic value from the stored spot and counted.",
        "Limit: A run restarted after an expiry, with no spot bar of that day, fails.",
        "Limit: The exercise STT is unchecked.",
    ]


def _html(cells: Sequence[_Cell], trades: Sequence[Mapping[str, object]]) -> str:
    base = cells[0]
    labels = _labels(base.notes)
    if any(cell.notes.holdout_included for cell in cells):
        labels.insert(1, "This report includes the 2026 holdout.")
    heads = [
        f"slippage {c.notes.slippage_points}, delay {c.notes.fill_delay_bars}" for c in cells
    ]
    lines = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8"><title>Backtest report</title>',
        "<style>body{font-family:sans-serif}table{border-collapse:collapse;margin:1em 0}"
        "td,th{border:1px solid #999;padding:2px 8px;text-align:right}</style></head><body>",
        "<h1>Backtest report (APPROXIMATE)</h1>",
        *(f"<p><strong>{_text(w)}</strong></p>" for w in _warnings(cells)),
        "<ul>",
        *(f"<li>{_text(label)}</li>" for label in labels),
        "</ul>",
        "<h2>Results side by side</h2>",
        *_table(["", *heads], _summary_rows(cells)),
        "<h2>Counts</h2>",
        *_table(["", *heads], _count_rows(cells)),
    ]
    for title, pattern in (("year", "%Y"), ("month", "%Y-%m"), ("day", "%Y-%m-%d")):
        totals = [by_period(cell.after, pattern) for cell in cells]
        names = sorted({name for total in totals for name in total})
        rows = [(name, [_money(total.get(name, _ZERO)) for total in totals]) for name in names]
        lines += [f"<h2>PnL after costs by {title} (Rs)</h2>", *_table([title, *heads], rows)]
    lines += [
        f"<h2>Equity and drawdown, after costs, {_text(heads[0])}</h2>",
        *_chart("Equity (Rs)", base.summary_after.equity),
        *_chart("Drawdown (Rs)", base.summary_after.drawdown),
        f"<h2>Trades, {_text(heads[0])}</h2>",
        "<p>Every cell's trades are in trades.parquet.</p>",
    ]
    shown = [name for name, _ in _TRADE_COLUMNS[3:]]
    rows = [
        (str(number), [_shown(trade[name]) for name in shown])
        for number, trade in enumerate(trades, start=1)
    ]
    lines += _table(["", *shown], rows)
    return "\n".join([*lines, "</body></html>", ""])


# --- Tables ---------------------------------------------------------------------------------

_KEY_COLUMNS = (("run_id", "text"), ("slippage_points", "decimal"), ("fill_delay_bars", "count"))
_TRADE_COLUMNS = (
    *_KEY_COLUMNS,
    ("strategy", "text"),
    ("contract", "text"),
    ("side", "text"),
    ("units", "count"),
    ("intent", "text"),
    ("signal_bar_end", "time"),
    ("fill_bar_start", "time"),
    ("entry_price", "decimal"),
    ("exit_intent", "text"),
    ("exit_signal_bar_end", "time"),
    ("closed_at", "time"),
    ("closed_by", "text"),
    ("exit_price", "decimal"),
    ("costs", "decimal"),
    ("pnl_before_costs", "decimal"),
    ("pnl_after_costs", "decimal"),
    ("points_before_costs", "decimal"),
    ("points_after_costs", "decimal"),
)
_DAY_COLUMNS = (
    *_KEY_COLUMNS,
    ("date", "date"),
    ("pnl_before_costs", "decimal"),
    ("pnl_after_costs", "decimal"),
    ("equity_after_costs", "decimal"),
    ("drawdown_after_costs", "decimal"),
)


def _fixed(value: Decimal) -> Decimal:
    """An average or a share may have no end, and a column holds ten places."""
    return value.quantize(_PLACES)


def _shown(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return f"{value.normalize():f}"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value)


def _key(notes: RunNotes) -> dict[str, object]:
    return {
        "run_id": notes.run_id,
        "slippage_points": notes.slippage_points,
        "fill_delay_bars": notes.fill_delay_bars,
    }


def _trade_rows(cell: _Cell) -> list[dict[str, object]]:
    orders = {(o.broker, o.broker_order_id): o for o in cell.records.orders}
    rows: list[dict[str, object]] = []
    for trade in cell.closed:
        entry = orders.get((trade.broker, trade.entry_order_id))
        out = orders.get((trade.broker, trade.exit_order_id))
        assert trade.closed is not None and trade.exit_price is not None
        closed_by = "settlement" if trade.how_closed == "settlement" else None
        if closed_by is None:
            closed_by = "no stored order" if out is None else out.purpose
        rows.append(
            {
                **_key(cell.notes),
                "strategy": trade.strategy_id,
                "contract": trade.instrument_id,
                "side": trade.side.value,
                "units": trade.units,
                "intent": None if entry is None else entry.intent_id,
                "signal_bar_end": None if entry is None else entry.intent_ts,
                "fill_bar_start": trade.opened,
                "entry_price": _fixed(trade.entry_price),
                "exit_intent": None if out is None else out.intent_id,
                "exit_signal_bar_end": None if out is None else out.intent_ts,
                "closed_at": trade.closed,
                "closed_by": closed_by,
                "exit_price": _fixed(trade.exit_price),
                "costs": _fixed(trade.costs),
                "pnl_before_costs": _fixed(trade.gross),
                "pnl_after_costs": _fixed(trade.net),
                "points_before_costs": _fixed(trade.points(trade.gross)),
                "points_after_costs": _fixed(trade.points(trade.net)),
            }
        )
    return rows


def _day_rows(cell: _Cell) -> list[dict[str, object]]:
    after = cell.summary_after
    return [
        {
            **_key(cell.notes),
            "date": day,
            "pnl_before_costs": _fixed(cell.before[day]),
            "pnl_after_costs": _fixed(cell.after[day]),
            "equity_after_costs": _fixed(equity),
            "drawdown_after_costs": _fixed(drawdown),
        }
        for day, equity, drawdown in zip(
            sorted(cell.after), after.equity, after.drawdown, strict=True
        )
    ]


def write_report(folder: Path, cells: Sequence[RunRecords]) -> None:
    """report.html, trades.parquet and daily.parquet in `folder`, the cells in the order of
    slippage and then delay. The first of them has its trades and its curves in the page.
    """
    if not cells:
        raise ReportError("no records to report")
    ordered = sorted(cells, key=lambda c: (c.notes.slippage_points, c.notes.fill_delay_bars))
    if len({(c.notes.slippage_points, c.notes.fill_delay_bars) for c in ordered}) != len(ordered):
        raise ReportError("one cell of the grid was given twice")
    shared = {
        (c.notes.capital, c.notes.lot_size, c.notes.days, c.notes.data_label) for c in ordered
    }
    if len(shared) != 1:
        raise ReportError("the cells differ in capital, lot size, sessions or data")
    built = [_cell(records) for records in ordered]
    trades = [_trade_rows(cell) for cell in built]
    write_table(folder / "trades.parquet", _TRADE_COLUMNS, [r for rows in trades for r in rows])
    write_table(
        folder / "daily.parquet", _DAY_COLUMNS, [r for cell in built for r in _day_rows(cell)]
    )
    (folder / "report.html").write_bytes(_html(built, trades[0]).encode("utf-8"))
