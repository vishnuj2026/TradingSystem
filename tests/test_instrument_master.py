"""Canonical ids, chain queries and lot sizes as of a date (task P1-3).

All instruments, tokens, lot sizes, ticks and dates here are made up.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from trading.core.clock import EXCHANGE_TZ
from trading.core.errors import SafeMessageError
from trading.core.interfaces import InstrumentError, InstrumentMaster
from trading.core.models import BrokerInstrument, InstrumentRecord, InstrumentSnapshot
from trading.core.types import (
    BrokerName,
    InstrumentId,
    InstrumentKind,
    OptionType,
    cash_id,
    future_id,
    option_id,
)
from trading.instruments.master import SnapshotInstrumentMaster
from trading.storage.sqlite import SqliteInstrumentStore

ZERODHA = BrokerName("zerodha")
BEFORE = date(2026, 3, 1)  # history starts on D1
D1 = date(2026, 3, 2)
D2 = date(2026, 3, 3)
D3 = date(2026, 3, 4)
EXPIRY = date(2026, 3, 10)
NEXT_EXPIRY = date(2026, 3, 31)
AFTER = date(2026, 3, 11)


def record(
    instrument_id: InstrumentId,
    token: str,
    *,
    symbol: str | None = None,
    kind: InstrumentKind = InstrumentKind.OPT,
    exchange: str = "NFO",
    underlying: str = "NIFTY",
    expiry: date | None = None,
    strike: str | None = None,
    opt_type: OptionType | None = None,
    lot_size: int = 75,
    tick_size: str = "0.05",
    valid_from: date = D1,
    valid_to: date | None = None,
) -> InstrumentRecord:
    broker = BrokerInstrument(
        broker=ZERODHA,
        instrument_id=instrument_id,
        exchange=exchange,
        broker_symbol=symbol or f"SYM{token}",
        broker_token=token,
        lot_size=lot_size,
        tick_size=Decimal(tick_size),
    )
    return InstrumentRecord(
        instrument_id=instrument_id,
        kind=kind,
        exchange=exchange,
        underlying=underlying,
        expiry=expiry,
        strike=None if strike is None else Decimal(strike),
        opt_type=opt_type,
        isin=None,
        lot_size=lot_size,
        tick_size=Decimal(tick_size),
        valid_from=valid_from,
        valid_to=valid_to,
        brokers=(broker,),
    )


def option(
    strike: str,
    token: str,
    opt_type: OptionType = OptionType.CE,
    expiry: date = EXPIRY,
    **values: object,
) -> InstrumentRecord:
    instrument_id = option_id("NFO", "NIFTY", expiry, Decimal(strike), opt_type)
    return record(
        instrument_id,
        token,
        expiry=expiry,
        strike=strike,
        opt_type=opt_type,
        **values,  # type: ignore[arg-type]
    )


EQUITY = record(
    cash_id("NSE", "RELIANCE"),
    "11",
    symbol="RELIANCE",
    kind=InstrumentKind.EQ,
    exchange="NSE",
    underlying="RELIANCE",
    lot_size=1,
)
INDEX = record(
    cash_id("NSE", "NIFTY50"),
    "12",
    symbol="NIFTY 50",
    kind=InstrumentKind.IDX,
    exchange="NSE",
    lot_size=1,
)
FUTURE = record(
    future_id("NFO", "NIFTY", NEXT_EXPIRY),
    "13",
    kind=InstrumentKind.FUT,
    expiry=NEXT_EXPIRY,
)
CE = option("26000", "21")
PE = option("26000", "22", OptionType.PE)


def master(*records: InstrumentRecord) -> SnapshotInstrumentMaster:
    taken_at = datetime(2026, 3, 4, 8, tzinfo=EXCHANGE_TZ)
    return SnapshotInstrumentMaster(InstrumentSnapshot("made-up", taken_at, records))


def test_it_is_an_instrument_master() -> None:
    assert isinstance(master(), InstrumentMaster)


@pytest.mark.parametrize("expected", [EQUITY, INDEX, FUTURE, CE, PE], ids=lambda r: r.instrument_id)
def test_token_to_id_to_token_round_trips(expected: InstrumentRecord) -> None:
    subject = master(EQUITY, INDEX, FUTURE, CE, PE)
    token = expected.brokers[0].broker_token

    instrument_id = subject.from_broker(ZERODHA, token, D1)

    assert instrument_id == expected.instrument_id
    assert subject.to_broker(instrument_id, ZERODHA).broker_token == token


def test_a_broker_symbol_is_found_too() -> None:
    assert master(EQUITY, INDEX).from_broker(ZERODHA, "NIFTY 50", D1) == INDEX.instrument_id


def test_a_token_is_preferred_to_a_symbol_spelled_the_same() -> None:
    odd = record(cash_id("NSE", "ODD"), "99", symbol="11", kind=InstrumentKind.EQ)
    assert master(EQUITY, odd).from_broker(ZERODHA, "11", D1) == EQUITY.instrument_id


def test_a_symbol_of_two_instruments_is_not_guessed() -> None:
    other = record(
        cash_id("BSE", "RELIANCE"),
        "31",
        symbol="RELIANCE",
        kind=InstrumentKind.EQ,
        exchange="BSE",
        underlying="RELIANCE",
    )
    subject = master(EQUITY, other)
    with pytest.raises(InstrumentError):
        subject.from_broker(ZERODHA, "RELIANCE", D1)
    assert subject.from_broker(ZERODHA, "31", D1) == other.instrument_id


def test_a_reused_token_maps_by_date() -> None:
    old = option("26000", "500", valid_to=D2, expiry=D2)
    new = option("26100", "500", valid_from=D3)
    subject = master(old, new)

    assert subject.from_broker(ZERODHA, "500", D2) == old.instrument_id
    assert subject.from_broker(ZERODHA, "500", D3) == new.instrument_id


@pytest.mark.parametrize(
    ("broker", "token", "as_of"),
    [
        (ZERODHA, "404", D1),
        (BrokerName("upstox"), "21", D1),
        (ZERODHA, "21", BEFORE),
        (ZERODHA, "21", AFTER),
    ],
    ids=["unknown-token", "unknown-broker", "before-history", "after-expiry"],
)
def test_from_broker_returns_none_when_nothing_matches(
    broker: BrokerName, token: str, as_of: date
) -> None:
    assert master(CE).from_broker(broker, token, as_of) is None


@pytest.mark.parametrize(
    ("instrument_id", "broker"),
    [(InstrumentId("NSE:NOTHING"), ZERODHA), (CE.instrument_id, BrokerName("upstox"))],
)
def test_to_broker_raises_for_what_it_does_not_know(
    instrument_id: InstrumentId, broker: BrokerName
) -> None:
    with pytest.raises(InstrumentError):
        master(CE).to_broker(instrument_id, broker)


def test_a_synthesised_record_has_no_broker_name() -> None:
    made_up = replace(CE, brokers=(), synthesised=True)
    with pytest.raises(InstrumentError):
        master(made_up).to_broker(CE.instrument_id, ZERODHA)


def test_to_broker_gives_the_latest_values() -> None:
    old = option("26000", "21", valid_to=D2)
    new = option("26000", "77", valid_from=D3)
    assert master(new, old).to_broker(CE.instrument_id, ZERODHA).broker_token == "77"


def test_lot_and_tick_size_differ_on_each_side_of_a_change() -> None:
    old = option("26000", "21", lot_size=75, tick_size="0.05", valid_to=D2)
    new = option("26000", "21", lot_size=65, tick_size="0.10", valid_from=D3)
    subject = master(old, new)
    instrument_id = old.instrument_id

    assert (subject.lot_size(instrument_id, D2), subject.lot_size(instrument_id, D3)) == (75, 65)
    assert subject.tick_size(instrument_id, D2) == Decimal("0.05")
    assert subject.tick_size(instrument_id, D3) == Decimal("0.10")


@pytest.mark.parametrize("query", ["lot_size", "tick_size"])
@pytest.mark.parametrize(
    ("instrument_id", "on"),
    [(InstrumentId("NSE:NOTHING"), D1), (CE.instrument_id, BEFORE), (CE.instrument_id, AFTER)],
    ids=["unknown-contract", "before-history", "after-expiry"],
)
def test_sizes_have_no_default(query: str, instrument_id: InstrumentId, on: date) -> None:
    # CE is still open in this snapshot; after its expiry it is not listed all the same.
    with pytest.raises(InstrumentError):
        getattr(master(CE), query)(instrument_id, on)


def test_strikes_with_uneven_spacing_come_back_in_order() -> None:
    subject = master(
        option("26100", "1"),
        option("25950", "2"),
        option("26000", "3"),
        option("26000", "4", OptionType.PE),
        option("26500", "5", OptionType.PE),
        option("24000", "6", expiry=NEXT_EXPIRY),
    )
    assert subject.strikes("NIFTY", EXPIRY, D1) == (
        Decimal("25950"),
        Decimal("26000"),
        Decimal("26100"),
        Decimal("26500"),
    )


def test_expiries_are_in_order_and_include_the_expiry_day_itself() -> None:
    subject = master(option("26000", "23", expiry=NEXT_EXPIRY), CE, PE, INDEX)
    assert subject.expiries("NIFTY", D1) == (EXPIRY, NEXT_EXPIRY)
    assert subject.expiries("NIFTY", EXPIRY) == (EXPIRY, NEXT_EXPIRY)
    assert subject.expiries("NIFTY", AFTER) == (NEXT_EXPIRY,)


def test_an_expiry_with_only_a_future_is_not_a_chain_expiry() -> None:
    subject = master(CE, FUTURE)  # FUTURE is the only contract of NEXT_EXPIRY
    assert subject.expiries("NIFTY", D1) == (EXPIRY,)
    with pytest.raises(InstrumentError):
        subject.expiries("NIFTY", AFTER)


def test_a_past_date_includes_contracts_that_have_since_expired(tmp_path: Path) -> None:
    store = SqliteInstrumentStore(tmp_path / "instruments.sqlite")
    following = option("26000", "23", expiry=NEXT_EXPIRY)
    store.save([CE, following], datetime(2026, 3, 2, 8, tzinfo=EXCHANGE_TZ))
    later = option("26000", "23", expiry=NEXT_EXPIRY, valid_from=AFTER)
    store.save([later], datetime(2026, 3, 11, 8, tzinfo=EXCHANGE_TZ))

    subject = SnapshotInstrumentMaster(store.load(None, ["NIFTY"]))

    assert subject.expiries("NIFTY", D2) == (EXPIRY, NEXT_EXPIRY)
    assert subject.strikes("NIFTY", EXPIRY, D2) == (Decimal("26000"),)
    assert subject.expiries("NIFTY", AFTER) == (NEXT_EXPIRY,)


@pytest.mark.parametrize(
    ("underlying", "on"),
    [("BANKFAKE", D1), ("NIFTY", BEFORE), ("NIFTY", date(2026, 4, 1))],
    ids=["unknown-underlying", "before-history", "all-expired"],
)
def test_expiries_raises_when_nothing_is_known(underlying: str, on: date) -> None:
    with pytest.raises(InstrumentError):
        master(CE, FUTURE).expiries(underlying, on)


@pytest.mark.parametrize(
    ("expiry", "on"),
    [(date(2026, 3, 17), D1), (EXPIRY, BEFORE), (EXPIRY, AFTER), (NEXT_EXPIRY, D1)],
    ids=["unknown-expiry", "before-history", "expired", "future-only"],
)
def test_strikes_raises_when_nothing_is_known(expiry: date, on: date) -> None:
    with pytest.raises(InstrumentError):
        master(CE, FUTURE).strikes("NIFTY", expiry, on)


def test_a_contract_is_found_by_its_fields() -> None:
    subject = master(CE, PE)
    assert subject.contract("NIFTY", EXPIRY, Decimal("26000.0"), OptionType.PE) == PE.instrument_id
    assert subject.contract("NIFTY", EXPIRY, Decimal("26050"), OptionType.PE) is None
    assert subject.contract("SENSEX", EXPIRY, Decimal("26000"), OptionType.PE) is None


def test_a_contract_on_two_exchanges_is_not_guessed() -> None:
    twin = record(
        option_id("BFO", "NIFTY", EXPIRY, Decimal("26000"), OptionType.CE),
        "41",
        exchange="BFO",
        expiry=EXPIRY,
        strike="26000",
        opt_type=OptionType.CE,
    )
    with pytest.raises(InstrumentError):
        master(CE, twin).contract("NIFTY", EXPIRY, Decimal("26000"), OptionType.CE)


def test_errors_are_safe_to_log() -> None:
    with pytest.raises(InstrumentError) as caught:
        master(CE).lot_size(InstrumentId("NSE:SECRETVALUE"), D1)
    assert isinstance(caught.value, SafeMessageError)
    assert "SECRETVALUE" not in str(caught.value)


@pytest.mark.parametrize("query", ["lot_size", "tick_size"])
def test_an_index_has_no_lot_or_tick(query: str) -> None:
    index = record(
        cash_id("NSE", "NIFTY50"),
        "12",
        kind=InstrumentKind.IDX,
        exchange="NSE",
        lot_size=0,
        tick_size="0",
    )
    with pytest.raises(InstrumentError, match="index"):
        getattr(master(index), query)(index.instrument_id, D1)
    assert (index.lot_size, index.tick_size) == (0, Decimal(0))  # the record keeps them
