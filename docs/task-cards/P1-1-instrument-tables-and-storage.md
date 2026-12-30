# P1-1: Instrument tables and operational storage

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Order: 1 of 6 (decision 39).

Goal: instruments and their broker mappings are stored in SQLite and survive restarts and expiry.

## Blocked by

| Item | State |
|---|---|
| SQLite or Postgres | **Open. Needed before approval.** This card is written for SQLite. |
| Storage interface | Approved in principle (decision 38). Review the proposal below. |
| Location of the instrument list | Decided: one shared reference database (decision 35). |

## Contract changes, for review before code

Proposed shape, not final. Nothing here is written until the owner approves it.
- A storage interface in core/interfaces.py for the reference database:
  `InstrumentStore.load(snapshot_id: str | None) -> InstrumentSnapshot` (None means the latest) and
  `InstrumentStore.save(records: Sequence[InstrumentRecord], taken_at: datetime) -> str`, which
  returns the new snapshot id.
- It needs two frozen dataclasses in core/models.py, `InstrumentRecord` (the instrument, its broker
  mappings, lot size, tick size, valid_from, valid_to) and `InstrumentSnapshot` (id, taken_at,
  records). **These two models go beyond what decision 38 names**, so they need approval too.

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

Open point: decision 35 lets only the daily refresh write. Expired contracts and old lot sizes
from before the first refresh (P1-3, after audit A-1) have no writer yet.

Done when: pytest, ruff and mypy are clean.
