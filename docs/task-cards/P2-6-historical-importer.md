# P2-6: Historical importer (NIFTY, India VIX and SENSEX 1-minute)

Status: approved with changes, 1 January 2027 (decisions 64 and 66). Step A is built (in review). Of
step B the parser, checker and store write are built (in review).
Needs: P2-4. Step A needs only what Phase 1 built.

Goal: all the 1-minute NIFTY spot, India VIX and SENSEX spot history the API allows is stored, validated, with
its source. The first target is 12 months.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| Historical API in the owner's plan | Verified 1 January 2027 (decision 67): NIFTY 50 and India VIX 1-minute history is available. | Nothing. |
| How far back 1-minute data goes | Verified: to 2015-01-09, nothing 15 years back. | Nothing. |
| Largest range per request | Verified: 60 days worked, 90 failed with `TransportError`; the API's message is not known. | Nothing. |
| Candle fields | Verified: stamped with the **start** of the minute (09:15 to 15:29, 375 a day), six values, index volume zero. Whether past candles are revised is **unverified** (Zerodha). | Nothing in the parser. |
| Rate limit of 3 requests a second | **Unverified** (Zerodha): documented, never tried. The transport already applies it. | Nothing. |
| Session | The token lives only in memory and the login command logs out, so the fetch needs its own login by the owner. Whether a second login in a day ends anything else is **unverified** (Zerodha). | Owner runs the fetch. |
| The 2026 NSE holidays | **Waits on the owner**, who verifies them first (decisions 31, 64). The validation cannot find missing sessions without a verified calendar, special sessions included. Earlier years are not verified either. | Step B's session check; M5. |
| Storage | P2-4 (signature review). | Step B. |

## Design (proposed)

Two steps, as for the login command (decision 54). Agents never run either against Zerodha.

- The 2026 holdout is enforced by the backtest, not here: everything is imported (decision 64).
- **Start stamp to end stamp:** step A saves the candles unchanged. The step B parser
  (`tools/history_parser.py`) is the one place where a candle stamped with its start becomes a
  `BarEvent` stamped with its end: `start_ts` is the candle's stamp, `end_ts` and `ts` come from
  `bar_end` of `hub/bar_builder.py` (P2-1). That the stamp is the start is verified (decision 67).
- **Step A, probe and fetch** (`tools/import_history.py`): the owner logs in, in a separate
  PowerShell window. The first run asks for a few days recent and old, for both indices, to answer
  the unverified rows. Then, on the owner's word, the range is fetched. Raw responses are saved
  under `/data/` unchanged (private), and the session is logged out. The index token comes from
  the reference database. No token or URL is printed or logged.
- **Step B, import** (offline, repeatable): parse the raw files, validate, write with source
  `zerodha` as the broker-history dataset (`is_backfill` true), and print a report.

Validation, refusing the whole day: unordered or duplicate timestamps; a timestamp off a whole
minute; a price that is not positive; high below open, close or low (and the
reverse); a value that does not fit. Reported, not refused: missing minutes, by count. Not stored,
and reported by date with candle count and first and last time: a day the calendar does not explain
(decision 69). Reported and failing the run: a trading day with no data.

**Step A results, 1 January 2027 (decision 67):** NIFTY50 1,107,423 candles and INDIAVIX 1,107,036
candles saved. A range other than the oldest whose first candle is more than 5 days after its start,
or that has none, is warned of and counted (decision 68). The session setup of
`tools/import_history.py` repeats that of `tools/login.py` on purpose; `preflight` is shared.

**Step B check of the saved files, 1 January 2027** (`tools/history_parser.py`, nothing stored,
with decision 69 as amended):

| | NIFTY50 | INDIAVIX |
|---|---|---|
| Days with candles (2015-01-09 to 2026-12-31) | 2966 | 2965 |
| Days accepted | 2866 | 2837 |
| Refused: timestamps off a whole minute (2015-06-22 to 2015-11-13) | 100 | 100 |
| Refused: high or low (2018-12-10 to 2019-01-02, 2019-01-08 to 2019-01-22) | 0 | 28 |
| Days with a session the calendar is missing | 16 | 16 |
| Calendar sessions with no candles (2024-01-22) | 1 | 1 |

No saved ranges overlap. Of the off-minute candles (10,693 and 10,751), about 98.6% are at second
:01 and about 1% at :02; none has a part of a second. The 16 days are 2015-11-11, 2016-10-30,
2017-10-19, 2018-11-07, 2019-10-27, 2020-11-14, 2021-11-04, 2022-10-24, 2023-11-12, 2024-01-20,
2024-03-02, 2024-05-18, 2024-11-01, 2025-10-21, 2026-02-01 and 2026-11-08 (2015-11-11 is also
refused as off-minute). 2024-03-02 and 2024-05-18 have two blocks each, 09:15-09:59 and
11:30-12:29.

**Check of 2 January 2027**, with decision 69 amended again (a day is stored only if the calendar
explains it) and the special sessions in the NSE calendar: accepted NIFTY50 2859, INDIAVIX 2830,
SENSEX 2170 days; not explained 8, 8 and 15.

**Since that check (decision 73):** 2024-01-22 and the one-window special sessions are in the NSE
calendar, and the checker lists the refused ranges above as known: it fails only on a new refused
day.

`special_sessions` in the calendar files can already hold a day with its own hours, weekend or
holiday included, but only one open and close per date. Nothing is added until the owner has
checked the dates against the circulars.

**SENSEX** (`BSE:SENSEX`, added 1 January 2027 on the owner's word): checked against the BSE
calendar. The probe and fetch results above are about NIFTY 50 and India VIX. SENSEX files have
since been saved; the store run below read 2185 accepted days and refused none. The BSE calendar is
still unverified and has no special sessions.

**Store write** (`tools/history_store.py`, `import_history store`, decision 76): offline. Every
accepted day of every index with files is written to `BROKER_HISTORY`, source `zerodha`,
`is_backfill` true, one write per day and index. Refused days are not written. Run on the saved
files on 1 January 2027, about 9 minutes, into `data/market/` (ignored by git):

| | Days written | Bars | Days not written |
|---|---|---|---|
| NIFTY50 | 2866 | 1070251 | 100 |
| INDIAVIX | 2837 | 1059377 | 128 |
| SENSEX | 2185 | 810916 | 0 |

Option data from the third-party folder is not imported here: it waits for A-1.

## Files

- src/trading/tools/import_history.py
- src/trading/tools/login.py (`preflight` made public, so that both commands refuse alike)
- src/trading/tools/history_parser.py
- src/trading/tools/history_store.py (the store write), tests/test_history_store.py
- tests/test_import_history.py, tests/fixtures/history/ (made-up rows only)
- docs/runbook-history.md (the owner's steps)
- docs/adapter-notes/zerodha.md (what the probe shows)
- docs/design-spec.md 5.16

Read first: CLAUDE.md, docs/adapter-notes/zerodha.md ("Historical candles"), docs/design-spec.md
5.16; docs/decisions.md (33, 34, 37, 49, 51).
Do not change: contract files; the transport's allow-list (the candle path is already on it).

## Acceptance tests (must pass; fake transport, made-up rows, no network)

- **M2:** each kind of bad data above is rejected and nothing of that day is stored.
- A good file imports; importing it again changes nothing.
- A candle stamped 09:15 becomes a bar from 09:15 to 09:16 with `ts` 09:16; the 15:29 candle ends
  at the close (step B).
- A missing trading day is reported by date.
- The range is split into requests no larger than the proven limit, with no gap or overlap.
- A failed or rejected request leaves what was already saved and says where to resume.
- No secret or URL appears in output, logs or saved files.

Step A acceptance: the login rules of P1-10 hold (nothing secret or URL printed or logged, logout
always); raw responses are saved unchanged and never overwritten; a fetch uses no range longer
than the probe proved; saved days are not asked again.

Done when: pytest, ruff and mypy are clean, and the owner's real run reports at least 12 months
imported. **Human review:** the login and fetch command.
