"""Zerodha's instrument dump as canonical instrument records (card P1-2).

The four files (NSE, BSE, NFO, BFO) are parsed together, because instrument_token is unique
across them. It is the only key: exchange_token repeats and is not read. tradingsymbol is never
parsed; a derivative is built from name, expiry, strike and instrument_type. last_price is
ignored and the dump has no ISIN. The whole dump is kept.

Nothing here downloads, stores or logs.
"""

from __future__ import annotations

import csv
import gzip
import io
import zlib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import yaml

from trading.core.errors import SafeMessageError
from trading.core.models import BrokerInstrument, InstrumentRecord
from trading.core.types import (
    BrokerName,
    InstrumentId,
    InstrumentKind,
    OptionType,
    cash_id,
    future_id,
    option_id,
)

BROKER = BrokerName("zerodha")
EXCHANGES = ("NSE", "BSE", "NFO", "BFO")
COLUMNS = (
    "instrument_token",
    "exchange_token",
    "tradingsymbol",
    "name",
    "last_price",
    "expiry",
    "strike",
    "tick_size",
    "lot_size",
    "instrument_type",
    "segment",
    "exchange",
)
MAX_DUMP_BYTES = 64 * 1024 * 1024  # of one file, after decompression
MAX_REJECT_FRACTION = Decimal("0.001")  # more rejected rows than this and the dump is not used
# Not one row of these may be rejected: their derivatives and their index rows.
CRITICAL_UNDERLYINGS = ("NIFTY", "BANKNIFTY", "SENSEX")

# segment to (the exchanges it may belong to, the instrument types it may hold)
_SEGMENTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "NSE": (("NSE",), ("EQ",)),
    "BSE": (("BSE",), ("EQ",)),
    "INDICES": (("NSE", "BSE"), ("EQ",)),
    "NFO-FUT": (("NFO",), ("FUT",)),
    "NFO-OPT": (("NFO",), ("CE", "PE")),
    "BFO-FUT": (("BFO",), ("FUT",)),
    "BFO-OPT": (("BFO",), ("CE", "PE")),
}


class LoadError(SafeMessageError):
    """The dump or the link file cannot be used. The message carries no data from either."""


class _Rejected(Exception):
    """One row. The argument is a fixed reason."""


@dataclass(frozen=True, slots=True)
class IndexLink:
    exchange: str
    tradingsymbol: str
    symbol: str  # canonical name
    underlying: str  # the name its derivatives use


@dataclass(frozen=True)
class ParseResult:
    records: tuple[InstrumentRecord, ...]
    rows: int
    rejected: Mapping[str, int]  # reason to number of rows
    counts: Mapping[tuple[str, str, InstrumentKind], int]  # by exchange, segment and kind
    missing_links: tuple[str, ...]  # "exchange tradingsymbol" of linked indices not in the dump
    critical_rejected: int  # rejected rows of CRITICAL_UNDERLYINGS
    critical_missing: tuple[str, ...]  # the missing_links of CRITICAL_UNDERLYINGS


def load_index_links(path: Path) -> tuple[IndexLink, ...]:
    keys = {"exchange", "tradingsymbol", "symbol", "underlying"}
    try:
        entries = yaml.safe_load(path.read_text(encoding="utf-8"))["indices"]
        if not all(
            set(entry) == keys and all(isinstance(v, str) and v for v in entry.values())
            for entry in entries
        ):
            raise LoadError("an index link does not have the four names")
        links = tuple(IndexLink(**entry) for entry in entries)
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
        raise LoadError("the index link file cannot be read") from None
    if len({(link.exchange, link.tradingsymbol) for link in links}) != len(links):
        raise LoadError("an index is linked twice")
    return links


def parse_dumps(dumps: Mapping[str, bytes], day: date, links: Sequence[IndexLink]) -> ParseResult:
    """`dumps` holds each exchange's file as received; `day` is when it was listed (IST)."""
    if set(dumps) != set(EXCHANGES):
        raise LoadError("the dump needs one file for each of the four exchanges")
    linked = {(link.exchange, link.tradingsymbol): link for link in links}
    rejected: Counter[str] = Counter()
    # What a name or tradingsymbol field holds in a row of a critical underlying. Matched
    # whole: nothing is parsed out of a tradingsymbol.
    critical = set(CRITICAL_UNDERLYINGS)
    critical.update(k.tradingsymbol for k in links if k.underlying in CRITICAL_UNDERLYINGS)
    critical_rejected = 0
    parsed: list[tuple[InstrumentRecord, str]] = []  # with the segment
    tokens: Counter[str] = Counter()
    seen_indices: set[tuple[str, str]] = set()
    rows = 0
    for exchange in EXCHANGES:
        for fields in _rows(dumps[exchange]):
            rows += 1
            try:
                if len(fields) != len(COLUMNS):
                    raise _Rejected("wrong number of fields")
                row = dict(zip(COLUMNS, fields, strict=True))
                record = _record(row, exchange, day, linked)
            except _Rejected as reason:
                rejected[str(reason)] += 1
                # All fields: a row with the wrong number of them has no reliable columns.
                critical_rejected += not critical.isdisjoint(fields)
                continue
            tokens[row["instrument_token"]] += 1
            if row["segment"] == "INDICES":
                seen_indices.add((exchange, row["tradingsymbol"]))
            parsed.append((record, row["segment"]))

    # Rows that collide cannot be told apart, so none of them is taken.
    kept: list[tuple[InstrumentRecord, str]] = []
    for record, segment in parsed:
        if tokens[record.brokers[0].broker_token] > 1:
            rejected["duplicate token"] += 1
            critical_rejected += record.underlying in critical
        else:
            kept.append((record, segment))
    ids: Counter[InstrumentId] = Counter(record.instrument_id for record, _ in kept)
    records: list[InstrumentRecord] = []
    counts: Counter[tuple[str, str, InstrumentKind]] = Counter()
    for record, segment in kept:
        if ids[record.instrument_id] > 1:
            rejected["duplicate instrument id"] += 1
            critical_rejected += record.underlying in critical
            continue
        records.append(record)
        counts[(record.exchange, segment, record.kind)] += 1

    missing = set(linked) - seen_indices
    critical_missing = (k for k in missing if linked[k].underlying in CRITICAL_UNDERLYINGS)
    return ParseResult(
        records=tuple(records),
        rows=rows,
        rejected=dict(rejected),
        counts=dict(counts),
        missing_links=tuple(sorted(f"{e} {s}" for e, s in missing)),
        critical_rejected=critical_rejected,
        critical_missing=tuple(sorted(f"{e} {s}" for e, s in critical_missing)),
    )


def require_usable(result: ParseResult, max_reject_fraction: Decimal = MAX_REJECT_FRACTION) -> None:
    """A rejected row would be recorded as gone, so too many fail the whole load, and so does
    a single one of a critical underlying. So does a critical index that is not in the dump."""
    if result.critical_rejected:
        raise LoadError("a row of a traded underlying was rejected")
    if result.critical_missing:
        raise LoadError("an index of a traded underlying is missing")
    if not result.records or sum(result.rejected.values()) > result.rows * max_reject_fraction:
        raise LoadError("too many rows of the dump were rejected")


def _rows(body: bytes) -> list[list[str]]:
    """The data rows of one file. An empty, cut short or unreadable file fails the load."""
    try:
        if body.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as file:
                body = file.read(MAX_DUMP_BYTES + 1)
        if len(body) > MAX_DUMP_BYTES:
            raise LoadError("a dump is larger than the limit")
        if not body.endswith(b"\n"):
            raise LoadError("a dump is empty or cut short")
        text = io.StringIO(body.decode("utf-8"), newline="")
        rows = list(csv.reader(text, strict=True))
    except (OSError, EOFError, zlib.error, UnicodeDecodeError, csv.Error):
        raise LoadError("a dump cannot be read") from None
    if not rows or tuple(rows[0]) != COLUMNS:
        raise LoadError("a dump does not have the expected columns")
    if len(rows) == 1:
        raise LoadError("a dump has no rows")
    return rows[1:]


def _record(
    row: Mapping[str, str], file: str, day: date, links: Mapping[tuple[str, str], IndexLink]
) -> InstrumentRecord:
    exchange, segment, kind_text = row["exchange"], row["segment"], row["instrument_type"]
    symbol, token = row["tradingsymbol"], row["instrument_token"]
    if exchange != file:
        raise _Rejected("exchange does not match the file")
    if segment not in _SEGMENTS:
        raise _Rejected("unknown segment")
    exchanges, types = _SEGMENTS[segment]
    if exchange not in exchanges:
        raise _Rejected("segment does not match the exchange")
    if kind_text not in types:
        raise _Rejected("instrument type does not match the segment")
    if not (token.isascii() and token.isdigit()):
        raise _Rejected("bad token")
    if not symbol:
        raise _Rejected("missing symbol or name")

    is_index = segment == "INDICES"
    derivative = segment.endswith(("-FUT", "-OPT"))
    tick = _decimal(row["tick_size"], "bad tick size")
    if tick < 0 or (tick == 0 and not is_index):
        raise _Rejected("bad tick size")
    lot_text = row["lot_size"]
    if not (lot_text.isascii() and lot_text.isdigit()) or (int(lot_text) == 0 and not is_index):
        raise _Rejected("bad lot size")
    strike = _decimal(row["strike"], "bad strike")

    expiry: date | None = None
    opt_type: OptionType | None = None
    if derivative:
        underlying = row["name"]
        if not underlying:
            raise _Rejected("missing symbol or name")
        expiry = _expiry(row["expiry"])
        if kind_text == "FUT":
            if strike != 0:
                raise _Rejected("bad strike")
            kind = InstrumentKind.FUT
            instrument_id = future_id(exchange, underlying, expiry)
        else:
            if strike <= 0:
                raise _Rejected("bad strike")
            kind, opt_type = InstrumentKind.OPT, OptionType(kind_text)
            instrument_id = option_id(exchange, underlying, expiry, strike, opt_type)
    else:
        if row["expiry"]:
            raise _Rejected("bad expiry")
        if strike != 0:
            raise _Rejected("bad strike")
        link = links.get((exchange, symbol)) if is_index else None
        kind = InstrumentKind.IDX if is_index else InstrumentKind.EQ
        instrument_id = cash_id(exchange, link.symbol if link else symbol)
        underlying = link.underlying if link else symbol

    lot_size = int(lot_text)
    return InstrumentRecord(
        instrument_id=instrument_id,
        kind=kind,
        exchange=exchange,
        underlying=underlying,
        expiry=expiry,
        strike=strike if kind is InstrumentKind.OPT else None,
        opt_type=opt_type,
        isin=None,
        lot_size=lot_size,
        tick_size=tick,
        valid_from=day,
        valid_to=None,
        brokers=(BrokerInstrument(BROKER, instrument_id, exchange, symbol, token, lot_size, tick),),
    )


def _decimal(text: str, reason: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise _Rejected(reason) from None
    if not value.is_finite():
        raise _Rejected(reason)
    return value


def _expiry(text: str) -> date:
    if len(text) == 10:
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
    raise _Rejected("bad expiry")
