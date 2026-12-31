"""The Zerodha instrument dump loader (card P1-2), on made-up rows in the dump's format."""

from __future__ import annotations

import gzip
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from trading.core.models import InstrumentRecord
from trading.core.types import InstrumentKind, OptionType
from trading.instruments.loaders import zerodha
from trading.instruments.loaders.zerodha import (
    LoadError,
    ParseResult,
    load_index_links,
    parse_dumps,
    require_usable,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "instruments"
LINKS = load_index_links(ROOT / "config" / "zerodha-index-links.yaml")
DAY = date(2031, 3, 3)
HEADER = (
    "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,"
    "tick_size,lot_size,instrument_type,segment,exchange"
)
EQUITY = "901,9,OTHERCO,OTHER,0,,0,0.05,1,EQ,NSE,NSE"
OPTION = "902,9,X,NIFTY,0,2031-03-06,26100,0.05,65,CE,NFO-OPT,NFO"


def dumps(**extra: str) -> dict[str, bytes]:
    """The fixture, with rows added to the named exchange's file."""
    found = {name: (FIXTURES / f"{name}.csv").read_bytes() for name in ("NSE", "BSE", "NFO", "BFO")}
    for name, row in extra.items():
        found[name] += f"{row}\n".encode()
    return found


def parse(files: Mapping[str, bytes] | None = None) -> ParseResult:
    return parse_dumps(files or dumps(), DAY, LINKS)


def by_id(result: ParseResult) -> dict[str, InstrumentRecord]:
    return {record.instrument_id: record for record in result.records}


def test_known_rows_map_to_canonical_ids() -> None:
    result = parse()
    assert sorted(by_id(result)) == sorted(
        [
            "NSE:MADEUPCO",
            "NSE:NIFTY50",
            "NSE:NIFTYBANK",
            "NSE:MADEUP INDEX",
            "NSE:INDIAVIX",
            "BSE:MADEUPCO",
            "BSE:SENSEX",
            "NFO:NIFTY:FUT:2031-03-27",
            "NFO:NIFTY:OPT:2031-03-06:26000:CE",
            "NFO:NIFTY:OPT:2031-03-06:26000:PE",
            "NFO:MADEUPCO:OPT:2031-03-27:102.5:CE",
            "BFO:SENSEX:FUT:2031-03-27",
            "BFO:SENSEX:OPT:2031-03-04:85000:PE",
        ]
    )
    assert result.rows == 13
    assert result.rejected == {}
    assert result.missing_links == ()


def test_the_fields_of_each_kind() -> None:
    records = by_id(parse())
    equity = records["NSE:MADEUPCO"]
    assert (equity.kind, equity.underlying, equity.isin) == (InstrumentKind.EQ, "MADEUPCO", None)
    assert (equity.expiry, equity.strike, equity.opt_type) == (None, None, None)
    assert (equity.lot_size, equity.tick_size) == (1, Decimal("0.05"))
    assert (equity.valid_from, equity.valid_to) == (DAY, None)

    index = records["NSE:NIFTY50"]
    assert (index.kind, index.underlying) == (InstrumentKind.IDX, "NIFTY")
    assert (index.lot_size, index.tick_size) == (0, Decimal(0))
    assert records["NSE:NIFTYBANK"].underlying == "BANKNIFTY"
    assert records["BSE:SENSEX"].underlying == "SENSEX"
    assert records["NSE:MADEUP INDEX"].underlying == "MADEUP INDEX"
    assert records["NSE:INDIAVIX"].underlying == "INDIAVIX"

    future = records["NFO:NIFTY:FUT:2031-03-27"]
    assert (future.kind, future.strike, future.opt_type) == (InstrumentKind.FUT, None, None)
    assert future.expiry == date(2031, 3, 27)

    option = records["NFO:MADEUPCO:OPT:2031-03-27:102.5:CE"]
    assert (option.kind, option.underlying) == (InstrumentKind.OPT, "MADEUPCO")
    assert (option.strike, option.opt_type) == (Decimal("102.5"), OptionType.CE)


def test_the_broker_mapping_uses_the_instrument_token() -> None:
    (mapping,) = by_id(parse())["NFO:NIFTY:FUT:2031-03-27"].brokers
    assert (mapping.broker, mapping.broker_token, mapping.broker_symbol) == (
        "zerodha",
        "301",
        "NOTPARSED1",
    )
    assert (mapping.exchange, mapping.lot_size, mapping.tick_size) == ("NFO", 65, Decimal("0.1"))


def test_a_repeated_exchange_token_is_fine() -> None:
    # Every file of the fixture reuses exchange tokens 1 and 2.
    assert parse().rejected == {}


def test_counts_by_exchange_segment_and_kind() -> None:
    counts = parse().counts
    assert counts[("NSE", "INDICES", InstrumentKind.IDX)] == 4
    assert counts[("NFO", "NFO-OPT", InstrumentKind.OPT)] == 3
    assert sum(counts.values()) == 13


def test_a_compressed_dump_is_read() -> None:
    assert parse({name: gzip.compress(body) for name, body in dumps().items()}) == parse()


@pytest.mark.parametrize(
    ("file", "row", "reason"),
    [
        ("NSE", "901,9,X,X,0,,0,0.05,1,EQ,NSE", "wrong number of fields"),
        ("NSE", EQUITY + ",extra", "wrong number of fields"),
        ("NSE", EQUITY.replace("EQ,NSE,NSE", "EQ,MCX,NSE"), "unknown segment"),
        ("NSE", EQUITY.replace("EQ,NSE,NSE", "EQ,BSE,BSE"), "exchange does not match the file"),
        ("NSE", EQUITY.replace("EQ,NSE,NSE", "EQ,BSE,NSE"), "segment does not match the exchange"),
        ("NSE", EQUITY.replace(",EQ,", ",CE,"), "instrument type does not match the segment"),
        ("NSE", EQUITY.replace("901,", "abc,"), "bad token"),
        ("NSE", EQUITY.replace("OTHERCO", ""), "missing symbol or name"),
        ("NSE", EQUITY.replace("0.05", "0"), "bad tick size"),
        ("NSE", EQUITY.replace("0.05", "NaN"), "bad tick size"),
        ("NSE", EQUITY.replace(",1,EQ", ",0,EQ"), "bad lot size"),
        ("NSE", EQUITY.replace(",1,EQ", ",1.5,EQ"), "bad lot size"),
        ("NSE", EQUITY.replace(",0,,0,", ",0,2031-03-06,0,"), "bad expiry"),
        ("NSE", EQUITY.replace(",0,,0,", ",0,,5,"), "bad strike"),
        ("NFO", OPTION.replace("NIFTY", ""), "missing symbol or name"),
        ("NFO", OPTION.replace("2031-03-06", ""), "bad expiry"),
        ("NFO", OPTION.replace("2031-03-06", "20310306"), "bad expiry"),
        ("NFO", OPTION.replace("26100", "0"), "bad strike"),
        ("NFO", OPTION.replace("26100", "x"), "bad strike"),
        ("NFO", OPTION.replace("CE,NFO-OPT", "FUT,NFO-FUT"), "bad strike"),
    ],
)
def test_a_bad_row_is_rejected_and_counted(file: str, row: str, reason: str) -> None:
    result = parse(dumps(**{file: row}))
    assert result.rejected == {reason: 1}
    assert result.rows == 14
    assert len(result.records) == 13


def test_rows_that_share_a_token_are_all_rejected() -> None:
    result = parse(dumps(NSE=EQUITY.replace("901,", "301,")))  # a token of the NFO file
    assert result.rejected == {"duplicate token": 2}
    assert "NSE:OTHERCO" not in by_id(result)
    assert "NFO:NIFTY:FUT:2031-03-27" not in by_id(result)


def test_rows_that_give_one_id_are_all_rejected() -> None:
    result = parse(dumps(NSE=EQUITY.replace("OTHERCO", "MADEUPCO")))
    assert result.rejected == {"duplicate instrument id": 2}
    assert "NSE:MADEUPCO" not in by_id(result)


def test_a_linked_index_that_is_missing_is_named() -> None:
    files = dumps()
    files["BSE"] = files["BSE"].replace(b"202,2,SENSEX,SENSEX", b"202,2,OTHER,OTHER")
    assert parse(files).missing_links == ("BSE SENSEX",)


@pytest.mark.parametrize(
    ("file", "row", "name"),
    [
        ("NSE", b"102,2,NIFTY 50,NIFTY 50", "NSE NIFTY 50"),
        ("NSE", b"103,3,NIFTY BANK,NIFTY BANK", "NSE NIFTY BANK"),
        ("BSE", b"202,2,SENSEX,SENSEX", "BSE SENSEX"),
    ],
)
def test_a_missing_index_of_a_traded_underlying_fails_the_load(
    file: str, row: bytes, name: str
) -> None:
    files = dumps()
    assert row in files[file]
    files[file] = files[file].replace(row, row.split(b",")[0] + b",2,OTHER,OTHER")
    result = parse(files)
    assert (result.missing_links, result.critical_missing) == ((name,), (name,))
    with pytest.raises(LoadError, match="index of a traded underlying is missing"):
        require_usable(result, max_reject_fraction=Decimal(1))


def test_a_missing_india_vix_is_only_a_warning() -> None:
    files = dumps()
    row = b"105,5,INDIA VIX,INDIA VIX"
    assert row in files["NSE"]
    files["NSE"] = files["NSE"].replace(row, b"105,5,OTHER,OTHER")
    result = parse(files)
    assert (result.missing_links, result.critical_missing) == (("NSE INDIA VIX",), ())
    require_usable(result)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        f"{HEADER}\n".encode(),
        b"a,b\n1,2\n",
        f"{HEADER}\n{EQUITY}".encode(),  # cut short: no newline at the end
        f"{HEADER}\n{EQUITY}\n902,9,CUT".encode(),
        f'{HEADER}\n901,9,X,"never closed\n'.encode(),
        gzip.compress(f"{HEADER}\n{EQUITY}\n".encode())[:-10],
        f"{HEADER}\n{EQUITY}\n".encode("utf-16"),
    ],
)
def test_an_empty_or_truncated_dump_fails_the_load(body: bytes) -> None:
    with pytest.raises(LoadError):
        parse({**dumps(), "NSE": body})


def test_a_missing_file_fails_the_load() -> None:
    files = dumps()
    del files["BFO"]
    with pytest.raises(LoadError):
        parse(files)


@pytest.mark.parametrize("compress", [False, True])
def test_the_size_after_decompression_is_capped(
    compress: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(zerodha, "MAX_DUMP_BYTES", 100)
    files = dumps()
    with pytest.raises(LoadError):
        parse({k: gzip.compress(v) for k, v in files.items()} if compress else files)


def test_too_many_rejects_fail_the_load() -> None:
    result = parse(dumps(NSE=EQUITY.replace("EQ,NSE,NSE", "EQ,MCX,NSE")))
    with pytest.raises(LoadError):
        require_usable(result)  # 1 of 14 is over the limit
    require_usable(result, max_reject_fraction=Decimal("0.1"))
    require_usable(parse())


@pytest.mark.parametrize(
    "text",
    [
        "indices: 5",
        "indices: [{exchange: NSE}]",
        "indices:\n- {exchange: NSE, tradingsymbol: A, symbol: B, underlying: C, more: D}",
        "indices:\n- &a {exchange: NSE, tradingsymbol: A, symbol: B, underlying: C}\n- *a",
        "{",
    ],
)
def test_a_bad_link_file_is_refused(text: str, tmp_path: Path) -> None:
    path = tmp_path / "links.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(LoadError):
        load_index_links(path)


# --- Rows of the traded underlyings -----------------------------------------------------


def test_the_traded_underlyings_are_named() -> None:
    assert zerodha.CRITICAL_UNDERLYINGS == ("NIFTY", "BANKNIFTY", "SENSEX")


def refused_however_few(result: ParseResult) -> None:
    with pytest.raises(LoadError, match="traded underlying"):
        require_usable(result, max_reject_fraction=Decimal(1))


@pytest.mark.parametrize(
    ("file", "row"),
    [
        ("NFO", OPTION.replace("0.05", "x")),
        ("NFO", OPTION.replace("NIFTY", "BANKNIFTY").replace("0.05", "x")),
        ("BFO", "903,9,X,SENSEX,0,bad,85000,0.05,20,CE,BFO-OPT,BFO"),
        ("NFO", "902,9,X,NIFTY,0,2031-03-06"),  # too few fields
        ("NFO", OPTION.replace("CE,NFO-OPT", "CE,OTHER")),
        ("NSE", EQUITY.replace("OTHERCO", "NIFTY").replace("0.05", "x")),
    ],
)
def test_a_rejected_row_of_a_traded_underlying_fails_the_load(file: str, row: str) -> None:
    result = parse(dumps(**{file: row}))
    assert result.critical_rejected == 1
    refused_however_few(result)


@pytest.mark.parametrize(
    ("file", "start"),
    [("NSE", b"102,2,NIFTY 50"), ("NSE", b"103,3,NIFTY BANK"), ("BSE", b"202,2,SENSEX")],
)
def test_a_rejected_index_row_of_a_traded_underlying_fails_the_load(
    file: str, start: bytes
) -> None:
    files = dumps()
    assert start in files[file]
    files[file] = files[file].replace(start, b"abc" + start[3:])
    result = parse(files)
    assert result.critical_rejected == 1
    refused_however_few(result)


@pytest.mark.parametrize(
    "row",
    [
        OPTION.replace("902,", "302,").replace("26100", "26200"),  # a NIFTY token again
        OPTION.replace("26100", "26000"),  # a NIFTY contract again
    ],
)
def test_colliding_rows_of_a_traded_underlying_fail_the_load(row: str) -> None:
    result = parse(dumps(NFO=row))
    assert result.critical_rejected == 2
    refused_however_few(result)


@pytest.mark.parametrize("name", ["OTHER", "NIFTYNXT50", "SENSEX50"])
def test_a_rejected_row_of_another_underlying_only_counts(name: str) -> None:
    result = parse(dumps(NFO=OPTION.replace("NIFTY", name).replace("0.05", "x")))
    assert (result.rejected, result.critical_rejected) == ({"bad tick size": 1}, 0)
    require_usable(result, max_reject_fraction=Decimal("0.1"))


def test_a_derivative_without_an_index_link_is_not_an_error() -> None:
    result = parse(dumps(NFO=OPTION.replace("NIFTY", "FINNIFTY")))
    assert result.rejected == {}
    assert "NFO:FINNIFTY:OPT:2031-03-06:26100:CE" in by_id(result)
