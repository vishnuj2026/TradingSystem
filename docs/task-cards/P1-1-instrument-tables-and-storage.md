# P1-1: Instrument tables and operational storage

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Suggested order: 1 of 7.

Goal: instruments and their broker mappings are stored in SQLite and survive restarts and expiry.

## Blocked by

| Open decision | Blocks this card? |
|---|---|
| First broker | No. The tables are broker-neutral. |
| Second broker | No. `broker_instrument` holds any number of brokers. |
| Historical data source | No. |
| Audit of the 2021 to 2026 option data | No. The audit may later show fields the importer needs. |

Also needed before approval:
- **SQLite or Postgres.** decisions.md says SQLite at first but still lists this as open.
- **Where the instrument master lives.** `storage_namespace` gives each profile its own folder,
  and each backtest run its own. A backtest must still read the master. Proposed: one reference
  database outside the run folders. This touches the rule that profiles never share a namespace
  (spec 5.14), so the owner decides.

Read first: CLAUDE.md, docs/design-spec.md sections 4.3, 5.3 and 5.14, docs/decisions.md (data
decisions, 11, 13).

Files to create or change (proposed):
- src/trading/storage/sqlite.py
- src/trading/instruments/ (table definitions and access, on top of storage)
- tests/test_storage.py

Do not change: contract files. There is no storage interface and no instrument record in them. If
one is needed, stop and ask.

Requirements:
- Tables `instrument` and `broker_instrument`, using the standard library's `sqlite3`.
- Instrument rows have valid_from and valid_to. Lot size and tick size are versioned by date.
- Expired contracts are never deleted.
- Prices, strikes and tick sizes are stored exactly and read back as `Decimal`, never `float`.
- Times are stored in UTC.
- The schema has a version number, and an unknown version is refused.
- A failed write leaves the previous data intact.

Acceptance tests (must pass):
- A row written is read back equal, with `Decimal` values exact.
- Two lot sizes for one instrument are returned correctly on each side of the change date.
- An expired contract is still found after a later refresh that no longer lists it.
- A write that fails half way changes nothing.
- An unknown schema version is refused.

Done when: pytest, ruff and mypy are clean.
