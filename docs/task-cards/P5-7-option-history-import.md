# P5-7: Import the option history

Status: **DRAFT**, 2 January 2027. Not approved. Nothing is built.
Needs: A-1 (done; decisions 96 to 101), D-1 (note written, not approved), approval of the contract
change below.
Purpose: put the owner's option data into the market data store, for **research only** (decision
97).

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

## Blockers and what is proposed for each

1. **Expired contracts are not in the instrument master** (Zerodha lists live contracts only,
   **unverified** beyond that), and `write_bars` needs an `InstrumentRecord` for every id.
   Proposed: build one from underlying, expiry, strike and side, with a tick of 0.05, the fixed
   policy lot (decision 43; not the exchange's lot of that date) and `brokers=()`. **Marker:** an
   empty `brokers` means synthesised. No live path can trade one, since it has no broker symbol.
   A real field (`synthesised: bool`) is clearer and is a second contract change. These records are
   built for the import and the backtest run and are **not** written to the reference database.
2. **Source and dataset (contract change, needs approval).** Proposed: a new member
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
   - First step of the card: import one weekly zip, record time and size, then decide.
   - **Reading may be the larger problem:** `read_bars` reads every partition of a day and then
     filters. A backtest over about 1,340 days needs this measured, and probably a filter by
     expiry, in P5-8.
4. **Expiry rule (decision 101).** The file name date is a lookup key only: the expiry is the
   calendar's expiry on that date, or else the one a day before it (every difference the audit
   found is one day earlier). Anything else refuses the zip. The eight differing weeks are listed
   in `docs/data-audit-options.md`. Rows of 20211104 dated 4 November are after the expiry and are
   dropped.
5. **Spot.** The zips' spot files are flat values in 2021 to 2023, and one day appears in several
   zips. Proposed: **do not import them**; the backtest and decision 99's intrinsic value use the
   stored NIFTY50 candles from the broker's history. Needs the owner's yes.
6. **What the run records** (D-1): `dataset_id`, `excluded` and `row_rules` are written next to
   the imported data, for the backtest manifest.

## Files (proposed)

- `src/trading/tools/import_option_history.py`, `tests/test_import_option_history.py`
- `src/trading/core/types.py`, `docs/design-spec.md`, `docs/decisions.md`

## Acceptance (proposed; made-up zips only)

1. Each row rule drops exactly its rows and the counts by reason add up to rows read minus rows
   written.
2. The left-out files are never opened.
3. The expiry comes from the calendar, including a holiday week and a Muhurat week; a file date the
   calendar cannot explain refuses the zip and writes nothing of it.
4. Two imports give the same data and the same `dataset_id`.
5. The source folder is unchanged. No price or file content is printed or logged.
