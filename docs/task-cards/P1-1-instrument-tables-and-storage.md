# P1-1: Instrument tables and operational storage

Status: DONE, approved by the owner 30 December 2026 (decision 52), and hardened the same day.
Third of the three.

Goal: instruments and their broker mappings are stored in SQLite and survive restarts and expiry.

## Blocked by

| Item | State |
|---|---|
| SQLite or Postgres | Settled: SQLite, behind the storage interface (decision 44). |
| Storage interface and the two models | Approved (decision 50). |

## Contract changes (approved, decision 50)

A storage interface in core/interfaces.py for the reference database:
- `InstrumentStore.load(snapshot_id: str | None, underlyings: Collection[str]) -> InstrumentSnapshot`
  (None means the latest; only records whose `underlying` is listed are returned).
- `InstrumentStore.save(records: Sequence[InstrumentRecord], taken_at: datetime) -> str`, which
  returns the new snapshot id.

Two frozen dataclasses in core/models.py. One `InstrumentRecord` is one instrument for one validity
period:

| Field | Type | Meaning |
|---|---|---|
| `instrument_id` | `InstrumentId` | canonical id |
| `kind` | `InstrumentKind` | EQ, IDX, FUT or OPT |
| `exchange` | `str` | NSE, BSE, NFO or BFO |
| `underlying` | `str \| None` | the name derivatives use (`NIFTY`, also on `NSE:NIFTY50`) |
| `expiry` | `date \| None` | futures and options |
| `strike` | `Decimal \| None` | options |
| `opt_type` | `OptionType \| None` | options |
| `isin` | `str \| None` | equities; whether the dump has it is not verified |
| `lot_size` | `int` | the value `InstrumentMaster.lot_size` answers |
| `tick_size` | `Decimal` | the value the tick-size query answers |
| `valid_from` | `date` | first refresh date with these values |
| `valid_to` | `date \| None` | last date; None while still listed |
| `brokers` | `tuple[BrokerInstrument, ...]` | the existing model, one per broker |

`BrokerInstrument` also holds a lot and tick size. Those are each broker's own values, kept so that
P1-7 can flag a disagreement.

| `InstrumentSnapshot` field | Type | Meaning |
|---|---|---|
| `snapshot_id` | `str` | what a backtest records |
| `taken_at` | `datetime` | timezone-aware, stored in UTC |
| `records` | `tuple[InstrumentRecord, ...]` | everything known when it was taken |

## Snapshots and validity

- Each version of an instrument is stored once and never edited. A change, including a change of
  `valid_to`, stores a new version and marks the old one as replaced from that snapshot on.
- A snapshot is the set of versions known at its `taken_at`. So a later save never changes what an
  earlier snapshot id returns.
- `save` takes everything the dump lists on that day. Every record has `valid_from` equal to the
  date of `taken_at` in Asia/Kolkata and `valid_to` None; the store works out validity. It refuses
  anything else, an empty list, a repeated `instrument_id`, and a `taken_at` that is not later than
  the latest snapshot's.
- Changed values: the old version ends the day before, the new one starts that day. A second save on
  the same day replaces that day's version.
- `valid_to` of an **expired** contract (gone from the dump after its expiry) is its expiry date.
- `valid_to` of a contract that **disappears** from the dump while not expired, or of a cash
  instrument, is the date of the last save that listed it.
- A contract that comes back starts a new validity period.
- Every record from the loader sets `underlying`, also equities and indices (the symbol, or the
  name derivatives use), so that the filter on load finds them.

## Known limit

The store only sees the dumps that are saved. If refreshes are skipped past a contract's expiry, a
contract that vanished early looks expired: it gets its expiry date as `valid_to`, not the last
date it was listed. The daily refresh (P1-4) should report a skipped day.

## Concurrency and integrity (hardening)

- Connections wait 10 seconds for a lock (configurable in code), then raise `StorageError`.
- The writer uses write-ahead logging: a reader during a write sees the last committed snapshot.
  The database must be on a local disk.
- A partial unique index allows one open version per `instrument_id`. Schema version 2.

Read first: CLAUDE.md, docs/design-spec.md sections 4.3, 5.3 and 5.14, docs/decisions.md (data
decisions, 11, 13).

Files created or changed:
- src/trading/storage/sqlite.py (tables and access; nothing in instruments/, which may not import
  storage)
- src/trading/core/interfaces.py, src/trading/core/models.py
- src/trading/core/config.py (`storage.reference_db`)
- tests/test_storage.py, tests/test_contracts.py, tests/test_config.py

Contract files: only the changes listed above, after they are approved. Update the specification
(5.3, and 5.14 for decision 35) and the tests with them.

Requirements:
- Tables `instrument` and `broker_instrument`, using the standard library's `sqlite3`.
- Instrument rows have valid_from and valid_to. Lot size and tick size are versioned by date.
- Expired contracts are never deleted.
- Prices, strikes and tick sizes are stored exactly and read back as `Decimal`, never `float`.
- Times are stored in UTC.
- Current contracts come from the Zerodha dump only; nothing older is loaded (decision 41).
- One shared reference database outside the run folders (decision 35). Its path is a config value.
  Runs open it read-only; only the daily refresh writes.
- Each save has a snapshot id. Loading an id gives the same data later, so that a backtest can
  record it in its manifest (recording it is backtest work, not this card).
- The schema has a version number, and an unknown version is refused.
- A failed write leaves the previous data intact.

Acceptance tests (must pass):
- A row written is read back equal, with `Decimal` values exact.
- Two lot sizes for one instrument are returned correctly on each side of the change date.
- An expired contract is still found after a later refresh that no longer lists it.
- A write that fails half way changes nothing.
- An unknown schema version is refused.
- A read-only connection cannot write.
- Loading an earlier snapshot id gives the same records after a later save, including an
  instrument whose `valid_to` was set after that snapshot.
- `valid_to` is the expiry date for an expired option and the last listed date for a contract that
  disappears early.
- A load returns only the configured underlyings and indices.

Done when: pytest, ruff and mypy are clean.
