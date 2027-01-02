# P5-7: Import the option history

Status: **approved by the owner, 2 January 2027** (decision 104). **Step 1 is built**, not yet run on the
owner's data.
Needs: A-1 (done; decisions 96 to 101), D-1 (approved).
Purpose: put the owner's option data into the market data store, for **research only** (decision
97).

**Order of work (decision 113):** step 1 (one weekly zip, time and size measured) is built right
after P5-1. The import for M5 is the **2024 expiries only**.

## Rules that are already decided

- Read only: the source folder is never written to, and the zips are streamed, not extracted. The
  data and everything made from it stays private and is never committed.
- Left out: 20250925, 20251224 and the two futures files (decision 98).
- Row rules (decision 100), fixed now, every drop counted by reason: OI is not read at all
  (`open_interest` is empty); drop a zero or negative price, invalid OHLC, negative volume,
  non-zero seconds, a 15:30 stamp and a timestamp after the contract's expiry; of duplicate
  timestamps keep the first.
- A contract's expiry is the calendar's, not the file name's (decision 101).
- A stamp is the bar's start in IST: `end_ts` is one minute later.

## Blockers and what was decided for each

1. **Expired contracts are not in the instrument master** (Zerodha lists live contracts only,
   **unverified** beyond that), and `write_bars` needs an `InstrumentRecord` for every id.
   Build one from underlying, expiry, strike and side, with a tick of 0.05, the fixed
   policy lot (decision 43; not the exchange's lot of that date), `brokers=()` and
   `synthesised=True`, a new field (decision 104; contract change, below). No live path can trade
   one: it has no broker symbol, and the reference database refuses to store it. The records are
   built for the import and the backtest run only.
2. **Source and dataset (contract change, approved by decision 104).** A new member
   `BarDataset.OPTION_HISTORY` and the source tag `optionhistory`. `BrokerName` is a plain string,
   so no type changes, but the name then covers a non-broker; renaming it to a source name is more
   honest and touches much more. A separate dataset is needed in any case: a write replaces whole
   partitions, so it would replace broker history. Updates: `core/types.py`, spec 5.14, tests.
   `purge_source` already covers every dataset.
3. **Size.** About 104 million rows. Partitions are (day, underlying, expiry), so each zip owns
   its expiry's partitions and zips never replace each other's. Write one zip and one day at a
   time; run again replaces the same partitions, so a stopped import is simply repeated.
   - Measured on made-up bars: 78,000 rows are built in 1.2 s and written in 2.8 s. At that rate
     104 million rows take about an hour and a half in one process, **without** reading and
     parsing the zips, which is not measured. The store allows one writer.
   - Disk size is not measured. Made-up prices compress too well to say.
   - **First step (decision 104):** import one weekly zip, measure time and size, report, and only
     then the rest.
   - **Reading may be the larger problem:** `read_bars` reads every partition of a day and then
     filters. A backtest over about 1,340 days needs this measured, and probably a filter by
     expiry, in P5-8.
4. **Expiry rule (decision 101).** The file name date is a lookup key only: the expiry is the
   calendar's expiry on that date, or else the one a day before it (every difference the audit
   found is one day earlier). Anything else refuses the zip. The eight differing weeks are listed
   in `docs/data-audit-options.md`. Rows of 20211104 dated 4 November are after the expiry and are
   dropped.
5. **Spot.** The zips' spot files are flat values in 2021 to 2023, and one day appears in several
   zips. They are **not imported** (decision 104); the backtest and decision 99's intrinsic value
   use the stored NIFTY50 candles from the broker's history.
6. **What the run records** (D-1): `dataset_id`, `excluded` and `row_rules` are written next to
   the imported data, for the backtest manifest.

## Step 1 as built

    python -m trading.tools.import_option_history ZIP --lot-size 65

Bars go to `data/market/bars/option_history/`, with `import.json` beside them. Choices this card
did not fix, for the owner to change:

- **The lot size is a research assumption the owner chooses, not an exchange fact.** It is an
  argument (`--lot-size`). The exchange changed the NIFTY lot size several times between 2021 and
  2026, and no lot size history is kept (decision 43). It is not stored with the bars, but in
  `import.json`, per zip, with the row-rules version.
- A row that is not understood (columns missing, a time or number that cannot be read) is dropped
  and counted as `bad_row`. A row is counted once, for the first rule it breaks. Only a row that
  passes the other rules can be the "first" of its stamp.
- "After expiry" is at or after the close of the expiry day's session.
- The whole zip is refused, before anything is written, for: an option file whose name has another
  date, missing columns, no option files, a price with more than four decimals, or another imported
  zip with the same expiry (its partitions would be replaced).
- A zip already imported is refused if its contents or the lot size differ, and any import is
  refused if the stored data was made under another row-rules version. A write cannot remove a
  partition, so the way on is to remove the `option_history` folder and import again.
- `dataset_id` is the SHA-256 of one line per imported zip, in name order: name, size, the SHA-256
  of its contents, lot size and row-rules version. It is empty while any zip is only partly written.

## Files and tests it touches (listed before building, decision 104)

Found by searching `src` and `tests` for `InstrumentRecord(` and `BarDataset` on 2 January 2027.

| File | Change |
|---|---|
| `core/models.py` | `InstrumentRecord.synthesised: bool = False`, the last field (**contract**) |
| `core/types.py` | `BarDataset.OPTION_HISTORY = "option_history"` (**contract**; value decided, decision 105) |
| `storage/sqlite.py` | `save` refuses a synthesised record, so no column and no schema change |
| `tools/import_option_history.py` | new |
| `tests/test_contracts.py` | the list of `BarDataset` values; the default of `synthesised` |
| `tests/test_storage.py` | the refusal |
| `tests/test_parquet.py` | the new dataset is kept apart; a purge and `trade_dates` cover it |
| `tests/test_instrument_master.py` | `to_broker` refuses a synthesised record |
| `tests/test_import_option_history.py` | new |
| `docs/design-spec.md` | 5.3 (the field) and 5.14 (the dataset) |

Expected to need no change, since the field has a default and the datasets are looped over:
`instruments/` (loader, master, chain, checks), `storage/parquet.py`, `feeds/replay.py`,
`app/engine.py`, the other tools, and every other place a test builds an `InstrumentRecord`.

## Acceptance (made-up zips only)

1. Each row rule drops exactly its rows and the counts by reason add up to rows read minus rows
   written.
2. The left-out files are never opened.
3. The expiry comes from the calendar, including a holiday week and a Muhurat week; a file date the
   calendar cannot explain refuses the zip and writes nothing of it.
4. Two imports give the same data and the same `dataset_id`.
5. The source folder is unchanged. No price or file content is printed or logged.
