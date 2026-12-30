# P1-1: Instrument tables and operational storage

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Order: 1 of 6 (decision 39).

Goal: instruments and their broker mappings are stored in SQLite and survive restarts and expiry.

## Blocked by

| Item | State |
|---|---|
| SQLite or Postgres | Settled: SQLite, behind the storage interface (decision 44). |
| Storage interface and the two models | Approved in principle. **Review the proposal below before code.** |

## Contract changes, for review before code

Nothing here is written until the owner approves it.

A storage interface in core/interfaces.py for the reference database:
- `InstrumentStore.load(snapshot_id: str | None) -> InstrumentSnapshot` (None means the latest).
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

Read first: CLAUDE.md, docs/design-spec.md sections 4.3, 5.3 and 5.14, docs/decisions.md (data
decisions, 11, 13).

Files to create or change (proposed):
- src/trading/storage/sqlite.py
- src/trading/instruments/ (table definitions and access, on top of storage)
- tests/test_storage.py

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
- Loading an earlier snapshot id gives the same records after a later save.

Done when: pytest, ruff and mypy are clean.
