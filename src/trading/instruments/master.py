"""The instrument master, held in memory (spec 5.3).

The composition root loads a snapshot from the reference database and passes it in.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from trading.core.interfaces import InstrumentError, InstrumentMaster
from trading.core.models import BrokerInstrument, InstrumentRecord, InstrumentSnapshot
from trading.core.types import BrokerName, InstrumentId, InstrumentKind, OptionType
from trading.instruments.chain import ChainIndex, listed_on

# (broker, token or symbol) to the record versions that carry it.
_BrokerIndex = dict[tuple[BrokerName, str], list[InstrumentRecord]]


class SnapshotInstrumentMaster(InstrumentMaster):
    def __init__(self, snapshot: InstrumentSnapshot) -> None:
        self._versions: dict[InstrumentId, list[InstrumentRecord]] = {}
        self._by_token: _BrokerIndex = {}
        self._by_symbol: _BrokerIndex = {}
        for record in sorted(snapshot.records, key=lambda r: r.valid_from):
            self._versions.setdefault(record.instrument_id, []).append(record)
            for entry in record.brokers:
                self._by_token.setdefault((entry.broker, entry.broker_token), []).append(record)
                self._by_symbol.setdefault((entry.broker, entry.broker_symbol), []).append(record)
        self._chain = ChainIndex(snapshot.records)

    def to_broker(self, instrument_id: InstrumentId, broker: BrokerName) -> BrokerInstrument:
        """The mapping in the latest version of the contract, whether or not it still trades."""
        versions = self._versions.get(instrument_id)
        if versions:
            for entry in versions[-1].brokers:
                if entry.broker == broker:
                    return entry
        raise InstrumentError("this instrument has no mapping for this broker")

    def from_broker(
        self, broker: BrokerName, token_or_symbol: str, as_of: date
    ) -> InstrumentId | None:
        """Tokens are tried first, then symbols. Brokers reuse tokens, hence as_of."""
        key = (broker, token_or_symbol)
        for index in (self._by_token, self._by_symbol):
            found = {r.instrument_id for r in index.get(key, ()) if listed_on(r, as_of)}
            if len(found) > 1:
                raise InstrumentError("this broker name means more than one instrument")
            if found:
                return found.pop()
        return None

    def lot_size(self, instrument_id: InstrumentId, on: date) -> int:
        return self._tradable(instrument_id, on).lot_size

    def tick_size(self, instrument_id: InstrumentId, on: date) -> Decimal:
        return self._tradable(instrument_id, on).tick_size

    def expiries(self, underlying: str, on: date) -> Sequence[date]:
        return self._chain.expiries(underlying, on)

    def strikes(self, underlying: str, expiry: date, on: date) -> Sequence[Decimal]:
        return self._chain.strikes(underlying, expiry, on)

    def contract(
        self, underlying: str, expiry: date, strike: Decimal, opt_type: OptionType
    ) -> InstrumentId | None:
        return self._chain.contract(underlying, expiry, strike, opt_type)

    def _tradable(self, instrument_id: InstrumentId, on: date) -> InstrumentRecord:
        record = self._version(instrument_id, on)
        if record.kind is InstrumentKind.IDX:
            raise InstrumentError("an index has no lot or tick size")
        return record

    def _version(self, instrument_id: InstrumentId, on: date) -> InstrumentRecord:
        for record in self._versions.get(instrument_id, ()):
            if listed_on(record, on):
                return record
        raise InstrumentError("this instrument is not known on this date")
