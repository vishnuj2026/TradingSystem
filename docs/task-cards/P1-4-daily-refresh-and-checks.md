# P1-4: Sanity checks, daily refresh and refusal to start

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Order: 6 of 6 (decision 39).
Needs: P1-2, P1-3, P1-5.

Goal: the instrument master is refreshed daily, and the system does not start on a bad one.

## Blocked by

| Item | State |
|---|---|
| P1-2, P1-3, P1-5 | Needed first. |
| Hosting and operating system | **Open.** Needed to schedule the daily run. |
| Second broker checks (lot sizes agree, standby mappings) | Deferred with P1-7 and phase 8. |
| Calendar data for the expiry cross-check | 2021 to 2027 exist; only 2027, NSE and NIFTY, is checked (decision 31). |
| Daily chain snapshot (spec 5.3) | To decide: here or with the recorder (P6-3). |

Read first: CLAUDE.md, docs/design-spec.md sections 5.3 and 6 (startup order),
docs/decisions.md (11, 30, 31).

Files to create or change (proposed):
- src/trading/instruments/refresh.py, src/trading/instruments/checks.py
- the composition root (src/trading/app/engine.py) for the refusal to start
- tests/test_refresh.py

Do not change: contract files.

Requirements:
- Checks: row counts against the previous day, lot and tick sizes above zero, expiries are trading
  days, no token mapped to two instruments.
- Expiry mismatch with the calendar: flag it; the master wins.
- A failed refresh or check leaves the previous data intact, publishes `SystemAlert` and refuses
  to start. Using yesterday's master is not automatic.
- This task is the only writer of the reference database (decision 35). A successful refresh saves
  a new snapshot; a failed one saves none.
- Time comes from the injected `Clock`.
- With no valid session the refresh raises OPERATOR_NEEDED and publishes an alert. No retry loop
  (decision 49).
- Thresholds are config values, proposed by the card's implementer and agreed by the owner.

Acceptance tests (must pass):
- A good dump refreshes.
- A download failure, a sharp fall in row count, a zero lot size and a duplicate token each fail
  the refresh and leave the previous data.
- The engine refuses to start after a failed refresh.
- An expiry mismatch is flagged and the master's date is used.
- No valid session: one alert, OPERATOR_NEEDED, no download attempt and no retry.

Done when: pytest, ruff and mypy are clean. Human review: the refusal to start.
