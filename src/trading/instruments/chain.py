"""Chain queries over instrument records (spec 5.3).

The link between an index such as NSE:NIFTY50 and its contracts is the underlying name each
record carries, never a rule on the id.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from datetime import date
from decimal import Decimal

from trading.core.interfaces import InstrumentError
from trading.core.models import InstrumentRecord
from trading.core.types import InstrumentId, OptionType


def listed_on(record: InstrumentRecord, day: date) -> bool:
    """Whether this version of a contract was listed on that day.

    An expired contract is not listed after its expiry date, even while the last refresh that
    saw it is still the latest one.
    """
    if day < record.valid_from:
        return False
    if record.valid_to is not None and day > record.valid_to:
        return False
    return record.expiry is None or day <= record.expiry


class ChainIndex:
    """The derivative records of a snapshot, grouped by underlying name."""

    def __init__(self, records: Iterable[InstrumentRecord]) -> None:
        self._records: dict[str, list[InstrumentRecord]] = {}
        self._contracts: dict[tuple[str, date, Decimal, OptionType], set[InstrumentId]] = {}
        for record in records:
            underlying, expiry = record.underlying, record.expiry
            if underlying is None or expiry is None:
                continue
            self._records.setdefault(underlying, []).append(record)
            if record.strike is not None and record.opt_type is not None:
                key = (underlying, expiry, record.strike, record.opt_type)
                self._contracts.setdefault(key, set()).add(record.instrument_id)

    def _listed(self, underlying: str, on: date) -> Iterator[InstrumentRecord]:
        return (r for r in self._records.get(underlying, ()) if listed_on(r, on))

    def expiries(self, underlying: str, on: date) -> Sequence[date]:
        # Option expiries only: every date returned here has strikes.
        found = {
            r.expiry
            for r in self._listed(underlying, on)
            if r.expiry is not None and r.opt_type is not None
        }
        if not found:
            raise InstrumentError("no expiries are known for this underlying on this date")
        return tuple(sorted(found))

    def strikes(self, underlying: str, expiry: date, on: date) -> Sequence[Decimal]:
        found = {
            r.strike
            for r in self._listed(underlying, on)
            if r.expiry == expiry and r.strike is not None
        }
        if not found:
            raise InstrumentError("no strikes are known for this expiry on this date")
        return tuple(sorted(found))

    def contract(
        self, underlying: str, expiry: date, strike: Decimal, opt_type: OptionType
    ) -> InstrumentId | None:
        found = self._contracts.get((underlying, expiry, strike, opt_type), set())
        if len(found) > 1:
            raise InstrumentError("this contract is listed on more than one exchange")
        return next(iter(found), None)
