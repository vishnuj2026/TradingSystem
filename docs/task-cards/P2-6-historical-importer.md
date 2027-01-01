# P2-6: Historical importer (NIFTY 1-minute, and India VIX)

Status: DRAFT, 1 January 2027. Not approved. Do not implement.
Needs: P2-4. Step A needs only what Phase 1 built.

Goal: at least 12 months of 1-minute NIFTY spot bars are stored, validated, with their source.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| Historical API in the owner's plan | **Unverified** (Zerodha): its product page puts it in the paid Connect plan. Whether this key has it is not known. | Steps A and B. |
| How far back 1-minute data goes | **Unverified** (Zerodha). | The range. |
| Largest range per request | **Unverified** (Zerodha). Forum figures (60 days) do not count (decision 33). | The request loop. |
| 1-minute history for NIFTY 50 and India VIX (index tokens) | **Unverified** (Zerodha). | Both datasets. |
| Candle fields: whether the timestamp is the bar start; index volume; pre-open or post-close candles; whether past candles are revised | **Unverified** (Zerodha). | The parser and validation. |
| Rate limit of 3 requests a second | **Unverified** (Zerodha): documented, never tried. The transport already applies it. | Nothing. |
| Session | The token lives only in memory and the login command logs out, so the fetch needs its own login by the owner. Whether a second login in a day ends anything else is **unverified** (Zerodha). | Owner runs the fetch. |
| Which 12 months, and their calendar | **Waits on the owner.** 2026 is unverified (decision 31), and 2026 is also the holdout for the option data. The validation cannot find missing sessions without a verified calendar, special sessions included. | Step B's session check; M5. |
| Storage | P2-4, and the owner's answers there. | Step B. |

## Design (proposed)

Two steps, as for the login command (decision 54). Agents never run either against Zerodha.

- **Step A, probe and fetch** (`tools/import_history.py`): the owner logs in, in a separate
  PowerShell window. The first run asks for a few days recent and old, for both indices, to answer
  the unverified rows. Then, on the owner's word, the range is fetched. Raw responses are saved
  under `/data/` unchanged (private), and the session is logged out. The index token comes from
  the reference database. No token or URL is printed or logged.
- **Step B, import** (offline, repeatable): parse the raw files, validate, write with source
  `zerodha` as the broker-history dataset (`is_backfill` true), and print a report.

Validation, refusing the whole day: unordered or duplicate timestamps; a timestamp off a whole
minute or outside the session; a price that is not positive; high below open, close or low (and the
reverse); a value that does not fit. Reported, not refused: missing minutes, by count. Reported and
failing the run: a trading day with no data.

Option data from the third-party folder is not imported here: it waits for A-1.

## Files

- src/trading/tools/import_history.py
- src/trading/tools/history_parser.py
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
- A missing trading day is reported by date.
- The range is split into requests no larger than the proven limit, with no gap or overlap.
- A failed or rejected request leaves what was already saved and says where to resume.
- No secret or URL appears in output, logs or saved files.

Done when: pytest, ruff and mypy are clean, and the owner's real run reports at least 12 months
imported. **Human review:** the login and fetch command.
