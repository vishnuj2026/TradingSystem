"""The bars of the made-up day, worked out without the hub, and the two files' formats.

This is the independent calculation the committed expected bars come from (card P2-7). It must
not import trading.hub. It knows only this day: one session, 09:15 to 15:30.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from trading.core.clock import EXCHANGE_TZ
from trading.core.events import BarEvent, TickEvent
from trading.core.types import BrokerName, InstrumentId

MADE_UP = "# MADE-UP DATA for the golden replay: no broker or exchange data. See README.md."
SOURCE = "replay"
TICK_COLUMNS = (
    "instrument_id",
    "ts",
    "recv_ts",
    "price",
    "volume_delta",
    "open_interest",
    "bid",
    "ask",
)
BAR_COLUMNS = (
    "instrument_id",
    "timeframe",
    "start_ts",
    "end_ts",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "open_interest",
    "last_bid",
    "last_ask",
)
_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "1h": 60}
Row = tuple[str, ...]


def read_ticks(path: Path) -> list[TickEvent]:
    lines = path.read_text(encoding="ascii").splitlines()
    return [
        TickEvent(
            ts=datetime.fromisoformat(row["ts"]).astimezone(EXCHANGE_TZ),
            recv_ts=datetime.fromisoformat(row["recv_ts"]).astimezone(EXCHANGE_TZ),
            instrument_id=InstrumentId(row["instrument_id"]),
            price=Decimal(row["price"]),
            volume_delta=int(row["volume_delta"]),
            open_interest=int(row["open_interest"]) if row["open_interest"] else None,
            bid=Decimal(row["bid"]) if row["bid"] else None,
            ask=Decimal(row["ask"]) if row["ask"] else None,
            source=BrokerName(SOURCE),
        )
        for row in csv.DictReader(line for line in lines if not line.startswith("#"))
    ]


def expected_bars(
    ticks: Sequence[TickEvent], timeframes: Sequence[str], grace: timedelta
) -> list[Row]:
    """`ticks` in the order they arrived.

    A tick counts if it is stamped inside the session, arrives before its minute has been closed
    (the minute's end and the grace), and is not for a minute before one already begun.
    """
    minute = timedelta(minutes=1)
    newest: dict[str, datetime] = {}
    held: dict[tuple[str, str, datetime], list[TickEvent]] = {}
    for tick in ticks:
        opens = tick.ts.replace(hour=9, minute=15, second=0, microsecond=0)
        closes = tick.ts.replace(hour=15, minute=30, second=0, microsecond=0)
        if not opens <= tick.ts < closes:
            continue
        of_minute = tick.ts.replace(second=0, microsecond=0)
        if tick.recv_ts >= of_minute + minute + grace:
            continue
        if of_minute < newest.get(tick.instrument_id, of_minute):
            continue
        newest[tick.instrument_id] = of_minute
        for timeframe in timeframes:
            length = _MINUTES[timeframe] * minute
            start = opens + (tick.ts - opens) // length * length
            held.setdefault((tick.instrument_id, timeframe, start), []).append(tick)

    rows = []
    for (instrument, timeframe, start), inside in held.items():
        closes = start.replace(hour=15, minute=30)
        end = min(start + _MINUTES[timeframe] * minute, closes)
        prices = [t.price for t in inside]
        rows.append(
            _row(
                instrument,
                timeframe,
                start,
                end,
                prices[0],
                max(prices),
                min(prices),
                prices[-1],
                sum(t.volume_delta for t in inside),
                _last(t.open_interest for t in inside),
                _last(t.bid for t in inside),
                _last(t.ask for t in inside),
            )
        )
    return rows


def row(bar: BarEvent) -> Row:
    return _row(
        bar.instrument_id,
        bar.timeframe,
        bar.start_ts,
        bar.end_ts,
        bar.open,
        bar.high,
        bar.low,
        bar.close,
        bar.volume,
        bar.open_interest,
        bar.last_bid,
        bar.last_ask,
    )


def bars_csv(rows: Iterable[Row]) -> bytes:
    """The rows in a fixed order, so that the order of publication does not matter here."""
    lines = [MADE_UP, ",".join(BAR_COLUMNS)]
    lines += [",".join(r) for r in sorted(rows, key=lambda r: r[:3])]
    return ("\n".join(lines) + "\n").encode("ascii")


def _last(values: Iterable[object]) -> object:
    seen = [v for v in values if v is not None]
    return seen[-1] if seen else None


def _row(*values: object) -> Row:
    def text(value: object) -> str:
        if value is None:
            return ""
        if isinstance(value, datetime):
            return value.astimezone(EXCHANGE_TZ).isoformat()
        return str(value)

    return tuple(text(v) for v in values)
