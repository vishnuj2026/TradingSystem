# P1-4: Sanity checks, scheduled refresh and refusal to start

Status: approved 31 December 2026 without scheduling (decision 57). Checks, reports, alert and
refusal are built and wait for review. Scheduling is not to be built now.
Needs: P1-2, P1-3, P1-5, P1-10 (all built).

Goal: the system does not start on a bad or stale instrument list, and the owner is told why.

## What the login command already does (P1-10)

The owner's command is the daily refresh, run by hand (decision 54).

| Done | Where |
|---|---|
| Download the four dumps with a checked session | tools/login.py |
| Reject bad rows: a lot or tick size of zero (except an index), a token or canonical id that two rows share | instruments/loaders/zerodha.py |
| Fail on over 0.1% rejected rows, on any rejected NIFTY, BANKNIFTY or SENSEX row, and on a missing NIFTY 50, NIFTY BANK or SENSEX | instruments/loaders/zerodha.py |
| Refuse an empty exchange, or a total over 20% below the last snapshot | instruments/refresh.py |
| Save all or nothing; a failure keeps the earlier snapshot and the raw files | instruments/refresh.py, storage/sqlite.py |

One difference from the first draft of this card: a single zero lot size or duplicate token does
not fail the refresh. The bad rows are left out, and the load fails only at the limits above
(P1-2, approved).

## Built (31 December 2026)

| Done | Where | Commit |
|---|---|---|
| Paper, record and live refuse to start on a trading day without a snapshot from that day, at or after 08:30 IST | app/profiles.py, app/engine.py, storage/sqlite.py | 4c09962 |
| Expiry check: trading day and calendar rule; flags, keeps the master's date, counts what it could not check | instruments/checks.py, tools/login.py | 1197eb7 |
| Skipped trading days; `SystemAlert` when no snapshot is saved | instruments/checks.py, tools/login.py | ba84fae |
| Read-only report of the day's changes | tools/instrument_changes.py | 4ba6c50 |

Known limits:

- 08:30 is unverified: Zerodha's page says "around 08:30".
- A trading day is one with a session on any exchange in the calendar. A special session that is
  not in the calendar files counts as no trading day, so nothing is checked then.
- Which calendar data is verified (2027, NSE sessions, NIFTY rule) is written in checks.py, not in
  the calendar files. Extend it when more is checked.
- Alerts only reach the log file: there is no notifier yet.

## Backlog

- When the owner verifies the 2021 to 2026 calendar data, move the verified date ranges from
  instruments/checks.py into the calendar files' provenance.
- Muhurat and weekend special sessions are missing from the calendar, so such days are treated as
  non-trading: no freshness check, and they are never listed as skipped.

## Not now: scheduling and hosting

- A scheduled job cannot log in: automating the Zerodha login is blocked (decisions 46, 49, 51).
  Until that changes, the schedule is the owner running the command.
- A scheduled job, if one is built, raises OPERATOR_NEEDED and one alert when there is no valid
  session, and does not retry (decision 49). It also needs the access token to outlive the login
  process, and persisting a token is not decided (P1-10).
- Where it runs, and on which operating system, is open. It is the same open decision as for the
  recorder.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| Permission to automate the login | **Blocked** (decisions 46, 49, 51) | scheduling |
| Token persistence | **Open** | scheduling |
| Hosting and operating system | **Open** | scheduling, hosting |
| Calendar data checked beyond 2027 NSE and NIFTY | **Open** | how far the expiry check can be trusted |
| Second broker: lot sizes agree, standby mappings exist (spec 5.3) | Deferred with P1-7 and phase 8 | those two checks |

## Owner's answers (31 December 2026)

1. Refusal: only on a trading day per the calendar; the snapshot must be from today at or after
   08:30 IST; backtest is never refused; the error names the snapshot date.
2. The 20% and 0.1% limits stay constants; revisit after a week of real runs.
3. The versioned store is enough for the daily chain. The recorder archives prices, not chains.

## Files

- src/trading/instruments/checks.py, src/trading/instruments/refresh.py
- src/trading/app/profiles.py, src/trading/app/engine.py
- src/trading/tools/login.py, src/trading/tools/instrument_changes.py
- src/trading/storage/sqlite.py (read methods; not the contract)
- tests/test_checks.py, test_login_tool.py, test_instrument_changes.py, test_profiles.py,
  test_engine.py, test_storage.py

Read first: CLAUDE.md, docs/design-spec.md sections 5.3 and 6 (startup order),
docs/decisions.md (11, 30, 31, 46, 49, 54 to 56).

Do not change: contract files.

Time comes from the injected `Clock`. This task stays the only writer of the reference database
(decision 35).

## Acceptance tests (must pass)

- An expiry mismatch is flagged and the master's date is used.
- An expiry on a non-trading day is reported; a date the calendar does not cover is reported as
  unchecked.
- A skipped trading day is reported.
- On a trading day, paper, record and live refuse to start when the latest snapshot is not from
  today at or after 08:30 IST, or there is none; backtest is not refused.
- A failed or refused refresh publishes `SystemAlert`.
- Later, with scheduling: a run with no valid session raises one alert and OPERATOR_NEEDED, with
  no download attempt and no retry.

Done when: pytest, ruff and mypy are clean. Human review: the refusal to start (4c09962).
