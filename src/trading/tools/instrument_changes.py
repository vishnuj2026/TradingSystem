"""What changed in the instrument list between the last two days with a snapshot. Read only.

    python -m trading.tools.instrument_changes [--reference-db PATH]

Compares the latest snapshot with the last one of an earlier day (IST). Printed: counts by kind,
and for NIFTY, BANKNIFTY and SENSEX up to five instrument ids. No credentials, no network.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

from trading.core.clock import EXCHANGE_TZ
from trading.core.config import StorageConfig
from trading.core.models import InstrumentRecord
from trading.core.types import InstrumentId
from trading.storage.sqlite import SqliteInstrumentStore, StorageError

REPOSITORY = Path(__file__).resolve().parents[3]
NAMED = ("NIFTY", "BANKNIFTY", "SENSEX")
SHOWN = 5
_CHUNK = 500  # underlyings per query

Listed = Mapping[InstrumentId, InstrumentRecord]


def _listed(store: SqliteInstrumentStore, snapshot_id: str, names: Sequence[str]) -> Listed:
    found: dict[InstrumentId, InstrumentRecord] = {}
    for start in range(0, len(names), _CHUNK):
        for record in store.load(snapshot_id, names[start : start + _CHUNK]).records:
            if record.valid_to is None:
                found[record.instrument_id] = record
    return found


def _show(title: str, ids: Collection[InstrumentId], records: Listed) -> None:
    kinds = dict(sorted(Counter(records[i].kind.value for i in ids).items()))
    named = sorted(i for i in ids if records[i].underlying in NAMED)
    print(f"{title}: {len(ids)} {kinds}; {', '.join(NAMED)}: {len(named)}")
    for instrument_id in named[:SHOWN]:
        print("   ", instrument_id)


def _tokens(record: InstrumentRecord) -> dict[str, str]:
    return {b.broker: b.broker_token for b in record.brokers}


def compare(store: SqliteInstrumentStore) -> bool:
    """False if there are not two days to compare."""
    taken = [(i, at.astimezone(EXCHANGE_TZ).date()) for i, at in store.snapshots()]
    if not taken:
        return False
    new_id, new_day = taken[-1]
    earlier = [(i, day) for i, day in taken if day < new_day]
    if not earlier:
        return False
    old_id, old_day = earlier[-1]
    names = store.underlyings()
    old, new = _listed(store, old_id, names), _listed(store, new_id, names)
    gone = old.keys() - new.keys()
    expired = set()
    for i in gone:
        expiry = old[i].expiry
        if expiry is not None and expiry < new_day:
            expired.add(i)
    both = old.keys() & new.keys()
    print(f"{old_day}: {len(old)} listed; {new_day}: {len(new)} listed")
    _show("new", new.keys() - old.keys(), new)
    _show("gone, expired", expired, old)
    _show("gone, not expired", gone - expired, old)
    _show("lot size changed", {i for i in both if old[i].lot_size != new[i].lot_size}, new)
    _show("tick size changed", {i for i in both if old[i].tick_size != new[i].tick_size}, new)
    _show("token changed", {i for i in both if _tokens(old[i]) != _tokens(new[i])}, new)
    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m trading.tools.instrument_changes")
    parser.add_argument("--reference-db", type=Path, default=Path(StorageConfig().reference_db))
    args = parser.parse_args(argv)
    store = SqliteInstrumentStore(REPOSITORY / args.reference_db, read_only=True)
    try:
        if not compare(store):
            print("two days of snapshots are needed")
            return 1
    except StorageError as error:
        print(f"error: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
