# P1-4: Sanity checks, daily refresh and refusal to start

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Suggested order: 6 of 7.
Needs: P1-2, P1-3, P1-5.

Goal: the instrument master is refreshed daily, and the system does not start on a bad one.

## Blocked by

| Open decision | Blocks this card? |
|---|---|
| First broker | **Yes.** The refresh downloads and checks its dump. |
| Second broker | **Partly.** "Lot sizes agree across brokers" and "standby mappings exist" (spec 5.3) cannot be tested with one broker. Proposed: defer them to P1-7 and phase 8. |
| Historical data source | No. |
| Audit of the 2021 to 2026 option data | No. |

Also needed before approval:
- **Hosting and operating system**, to decide how the unattended daily run is scheduled (M1).
- **Checked calendar data.** The expiry cross-check (decisions 11 and 30) uses it. The files cover
  2021 to 2027, but 2026 and earlier, BSE and SENSEX are not checked (decision 31).
- Whether the daily chain snapshot (spec 5.3) is built here or with the recorder (P6-3).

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
- Time comes from the injected `Clock`.
- Thresholds are config values, proposed by the card's implementer and agreed by the owner.

Acceptance tests (must pass):
- A good dump refreshes.
- A download failure, a sharp fall in row count, a zero lot size and a duplicate token each fail
  the refresh and leave the previous data.
- The engine refuses to start after a failed refresh.
- An expiry mismatch is flagged and the master's date is used.

Done when: pytest, ruff and mypy are clean. Human review: the refusal to start.
