# P1-4: Sanity checks, scheduled refresh and refusal to start

Status: DRAFT, 30 December 2026, updated 31 December 2026. Not approved. Do not implement.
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

## What remains

### Checks

- Every expiry is a trading day of its exchange. An expiry that does not match the calendar's rule
  is flagged, and the master's date is used (decisions 11 and 30). The check must say what it
  could not check: only 2027, NSE and NIFTY, is verified (decision 31).
- Report a skipped day: the store cannot date a contract that vanished between two saves (P1-1,
  known limit).
- Report the day's changes (new, gone, lot, tick, token). Today it is a script in
  docs/milestone-M1.md.

### Refusal to start

- Nothing does it yet. A failed refresh saves nothing, so the last good snapshot stays and looks
  usable. Proposed: paper, record and live refuse unless the latest snapshot was taken today (IST).
  It can be built as a profile guard, like P1-8, before those profiles can start.
- A failed or refused refresh publishes `SystemAlert`. The command now only prints and logs the
  error type.

### Scheduling

- A scheduled job cannot log in: automating the Zerodha login is blocked (decisions 46, 49, 51).
  Until that changes, the schedule is the owner running the command.
- A scheduled job, if one is built, raises OPERATOR_NEEDED and one alert when there is no valid
  session, and does not retry (decision 49). It also needs the access token to outlive the login
  process, and persisting a token is not decided (P1-10).

### Hosting

- Where it runs, and on which operating system, is open. It is the same open decision as for the
  recorder.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| Owner's approval of this card and the decisions below | **Open** | everything |
| Permission to automate the login | **Blocked** (decisions 46, 49, 51) | scheduling |
| Hosting and operating system | **Open** | scheduling, hosting |
| Calendar data checked beyond 2027 NSE and NIFTY | **Open** | how far the expiry check can be trusted |
| Second broker: lot sizes agree, standby mappings exist (spec 5.3) | Deferred with P1-7 and phase 8 | those two checks |

The checks and the refusal to start need no login automation and no hosting.

## Decisions for the owner

1. Refusal to start: is "latest snapshot taken today (IST)" the rule? On a non-trading day it
   would refuse too.
2. Do the 20% and 0.1% limits stay constants, or become config values?
3. Spec 5.3 asks for a daily chain snapshot. The store keeps every version of every instrument. Is
   that enough, or does the recorder (P6-3) archive chains as well?

## Files (proposed)

- src/trading/instruments/checks.py (new), src/trading/instruments/refresh.py
- src/trading/app/profiles.py or src/trading/app/engine.py (the refusal)
- src/trading/tools/login.py (the alert and the reports)
- tests/test_refresh.py, tests/test_profiles.py

Read first: CLAUDE.md, docs/design-spec.md sections 5.3 and 6 (startup order),
docs/decisions.md (11, 30, 31, 46, 49, 54 to 56).

Do not change: contract files.

Time comes from the injected `Clock`. This task stays the only writer of the reference database
(decision 35).

## Acceptance tests (must pass)

- An expiry mismatch is flagged and the master's date is used.
- An expiry on a non-trading day is reported; a date the calendar does not cover is reported as
  unchecked.
- A skipped day is reported.
- Paper, record and live refuse to start when the latest snapshot is not from today, or there is
  none; backtest is not refused.
- A failed or refused refresh publishes `SystemAlert`.
- A scheduled run with no valid session, if scheduling is approved: one alert, OPERATOR_NEEDED, no
  download attempt and no retry.

Done when: pytest, ruff and mypy are clean. Human review: the refusal to start.
