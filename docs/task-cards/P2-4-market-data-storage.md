# P2-4: Parquet storage and end-of-day compaction

Status: built, 1 January 2027, in review (decisions 61 and 72). The owner approved the
`MarketDataStore` signatures; they are in `core/interfaces.py`.
Needs: P2-1, P2-3.

Goal: a day's ticks and bars are kept in a form a backtest can read.

## Not yet verified

Comparing our 1m bars with the broker's (Zerodha): candle timestamps, availability for the same
day, later revisions. No real day has been compacted.

## Design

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

Approved (decision 61): pyarrow, pinned; `data/market/`, read-only for runs, written only by the
importer and compaction, config value `storage.market_data`; every source of a bar is recorded and
a purge removes each bar that includes it.

- Every bar row stores **both** `ts_start` and `ts_end`. Storage computes neither: the end stamp is
  set before it arrives, by the bar builder (ticks) or by the P2-6 step B parser (candles, which
  are stamped with their start), both using `bar_end` of `hub/bar_builder.py`.

Added on review (decision 75):

- A write that would leave a partition with fewer rows is refused unless `allow_shrink` is given.
  It returns `WriteCounts` (rows replaced and written).
- `writer.lock` in the market data folder allows one writer. A stale one is removed by hand.
- The compaction gets bars through the hub's `on_closed` callback, counts the day as heard to the
  later of the last tick and the journal's clean-stop marker, and refuses a day with ticks and no
  calendar session.

`instruments` is passed to the writes because the underlying, expiry, strike and type columns come
from instrument data: a canonical id is never split.

## Run

`python -m trading.tools.compact_eod --journal FOLDER --day YYYY-MM-DD [--config FILE] [--allow-shrink]`

## Files

- src/trading/core/interfaces.py (`MarketDataStore`), core/models.py (`StoredBar`, `WriteCounts`),
  core/types.py (`BarDataset`)
- src/trading/core/config.py (`storage.market_data`)
- src/trading/storage/parquet.py
- src/trading/tools/compact_eod.py
- src/trading/hub/hub.py, hub/journal.py, app/engine.py (decision 75)
- pyproject.toml
- tests/test_parquet.py, tests/test_compact_eod.py, tests/test_contracts.py, tests/test_config.py,
  tests/test_architecture.py
- docs/design-spec.md 5.14

Read first: CLAUDE.md, docs/design-spec.md 5.14, 5.17; docs/decisions.md ("Data decisions", 51).

## Acceptance tests (must pass; made-up rows, temporary folder)

- Bars and ticks round-trip exactly, in time order.
- A candle stamped 09:15, converted by the parser, is stored with start 09:15 and end 09:16 and
  reads back so.
- A row without a source, a naive datetime or a value that does not fit is refused and nothing is
  written.
- Purging one source removes every row that includes it and nothing else.
- Compacting the same journal twice gives the same data.
- A failure half way leaves the earlier files as they were.
- A smaller partition is refused and nothing changes; a second writer is refused.
- With no clean-stop marker the last bar is dropped; with one it is kept.

Done when: pytest, ruff and mypy are clean.
