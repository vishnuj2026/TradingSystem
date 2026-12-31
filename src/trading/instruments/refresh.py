"""One instrument refresh: parse the day's four dumps, check them, save one snapshot.

Card P1-10, step B; P1-4 will share it. Nothing here downloads. A refused or failed refresh saves
nothing, because a save records every instrument that is not listed as gone.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from trading.core.clock import EXCHANGE_TZ
from trading.core.errors import SafeMessageError
from trading.core.models import InstrumentRecord
from trading.instruments.loaders.zerodha import (
    EXCHANGES,
    IndexLink,
    parse_dumps,
    require_usable,
)

MAX_COUNT_DROP = Decimal("0.20")  # the listed total may shrink by at most this in one refresh

_log = logging.getLogger(__name__)


class RefreshRefused(SafeMessageError):
    """A guard stopped the save."""


class EmptyExchange(RefreshRefused):
    pass


class CountDropped(RefreshRefused):
    pass


class RefreshStore(Protocol):
    def save(self, records: Sequence[InstrumentRecord], taken_at: datetime) -> str: ...

    def listed_count(self) -> int | None:
        """Instruments listed in the latest snapshot; None if there is no snapshot."""
        ...


@dataclass(frozen=True, slots=True)
class Refreshed:
    snapshot_id: str
    records: int
    listed: tuple[InstrumentRecord, ...]  # what was saved, for the checks that follow


def refresh(
    dumps: Mapping[str, bytes],
    taken_at: datetime,
    links: Sequence[IndexLink],
    store: RefreshStore,
) -> Refreshed:
    """`dumps` holds each exchange's file as received, `taken_at` when it was listed."""
    result = parse_dumps(dumps, taken_at.astimezone(EXCHANGE_TZ).date(), links)
    listed = Counter(record.exchange for record in result.records)
    _log.info(
        "instrument dumps parsed: rows %d, by exchange %s, rejected %s",
        result.rows,
        dict(listed),
        dict(result.rejected),
    )
    if result.missing_links:
        _log.warning("linked indices not in the dump: %s", ", ".join(result.missing_links))
    for exchange in EXCHANGES:  # first, so that an empty exchange is named
        if not listed[exchange]:
            raise EmptyExchange(f"no instrument of {exchange}")
    require_usable(result)
    previous = store.listed_count()
    if previous is not None and len(result.records) < previous * (1 - MAX_COUNT_DROP):
        raise CountDropped(f"the total dropped by more than {MAX_COUNT_DROP}")
    snapshot_id = store.save(result.records, taken_at)
    return Refreshed(snapshot_id, len(result.records), result.records)
