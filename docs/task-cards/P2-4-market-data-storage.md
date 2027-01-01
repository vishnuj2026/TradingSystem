# P2-4: Parquet storage and end-of-day compaction

Status: DRAFT, 1 January 2027. Not approved. Do not implement.
Needs: P2-1, P2-3.

Goal: a day's ticks and bars are kept in a form a backtest can read.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| A Parquet library | **Waits on the owner:** a new runtime dependency (proposed: pyarrow, pinned). | Everything. |
| Where shared market data lives | **Waits on the owner.** Run folders are private to a run (spec 5.14), but imported and recorded data must be read by backtests. Proposed: `data/market/`, shared like the reference database, read-only for runs, written only by the importer and compaction; a config field `storage.market_data`. The spec must say so. | The layout. |
| New interface `MarketDataStore` in core/interfaces.py | **Contract change, for review.** `ReplayFeed` lives in feeds, which may not import storage. Proposed calls: write bars or ticks of one day, read in time order, purge one source. Signatures to be shown before code. | Code. |
| A bar from two sources (plan's design item) | **Waits on the owner.** Proposed: the store records every contributing source, and purging a source removes each bar that includes it. `BarEvent` is unchanged. It first matters with failover (P8-2). | The column design. |
| Comparing our 1m bars with the broker's | **Unverified** (Zerodha): candle timestamps, availability for the same day, later revisions. | The comparison against real data; not the code that compares two sets. |

## Design (proposed)

- Partitions: dataset, trade_date, underlying, and expiry for options. Strike and option type are
  columns.
- `ts_start` in UTC nanoseconds. Prices and strikes as fixed-point decimals; a value that does not
  fit is refused, never rounded. Volume in units.
- Every row has `source`. A row without one is refused (`BarEvent.source` is optional in the
  contract).
- Bars built from ticks and bars taken from the broker's history are separate datasets; neither
  overwrites the other.
- Writing a day is atomic and repeatable: a second run replaces that day's files, never appends.
- Compaction (`tools/compact_eod`): journal to ticks and 1m bars, then compare row counts. Journals
  are not deleted by this card.

## Files

- src/trading/core/interfaces.py (`MarketDataStore`, after review)
- src/trading/core/config.py (`storage.market_data`)
- src/trading/storage/parquet.py
- src/trading/tools/compact_eod.py
- pyproject.toml
- tests/test_parquet.py, tests/test_compact_eod.py, tests/test_contracts.py, tests/test_config.py,
  tests/test_architecture.py
- docs/design-spec.md 5.14

Read first: CLAUDE.md, docs/design-spec.md 5.14, 5.17; docs/decisions.md ("Data decisions", 51).

## Acceptance tests (must pass; made-up rows, temporary folder)

- Bars and ticks round-trip exactly, in time order.
- A row without a source, a naive datetime or a value that does not fit is refused and nothing is
  written.
- Purging one source removes every row that includes it and nothing else.
- Compacting the same journal twice gives the same data.
- A failure half way leaves the earlier files as they were.

Done when: pytest, ruff and mypy are clean.
