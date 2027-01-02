# A-1: Audit of the 2021 to 2026 NIFTY option data (pre-backtest task)

Status: **run 2 January 2027 on the owner's prompt; approved. The data passes for research only**
(decisions 96 to 101; report `docs/data-audit-options.md`). May run at any time in Phase 2 (decision 65). Not part of Phase 1
(decision 42). Needed before any backtest result from this data is relied on.

Goal: we know what the data is and how far it can be trusted.

The data: 1-minute NIFTY options, January 2021 to May 2026, a zip of about 980 MB from a
third-party public Google Drive folder. Provenance and terms are unknown. It is a research dataset
until this audit passes (decision 34). It is never committed to the repository.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| The zip unpacked under `/data/` | **Waits on the owner:** say where it is. | Everything. |
| Provenance and terms of the data | Unknown (decision 34). | Relying on it, not auditing it. |
| Comparing with broker spot | P2-6 (**unverified** Zerodha history). | The parity and one-minute shift checks, which can use it. |

Files to create (proposed): src/trading/tools/audit_options.py, tests/test_audit_options.py (made-up
rows), and the report in docs/.

## Seen in one sample expiry folder, to be confirmed

Recorded from the owner's report. None of it is checked across the data.

- One folder per expiry (`YYYYMMDD`).
- One CSV per strike and side, plus `nifty_spot.csv`.
- Columns: Date, Timestamp, Open, High, Low, Close, Volume, OI, Ticker.
- Timestamps `dd-mm-yyyy HH:MM:SS`, no timezone, bar start, 09:15 to 15:29.
- The spot file has Open=High=Low=Close and Volume=0 on every row: not real candles.
- Illiquid strikes have missing minutes.
- The strike window looks fixed per expiry.
- Volume appears to be in units.
- Ticker is not in Zerodha's format.
- Provenance and terms unknown.

## Scope (proposed)

- Confirm each item above over every expiry folder.
- Work through the data audit checklist in docs/decisions.md. No lot size history is needed
  (decision 43).
- Read the data only. Unpack it under `/data/`, which git ignores.

Acceptance (proposed): a written report that says, for each item, confirmed, not confirmed or could
not be checked, with counts; the owner decides whether the data passes.
