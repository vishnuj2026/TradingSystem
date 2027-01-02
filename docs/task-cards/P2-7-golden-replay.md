# P2-7: Golden replay fixture of one day

Status: approved with a made-up day, 1 January 2027 (decision 63). Built 2 January 2027 (decision 81); not yet reviewed.
Needs: P2-5.

Goal: any change that alters the bars of a known day fails a test.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| The plan says "one recorded day" | Decided (63). Broker data may not be committed (decision 51), and there is no recorder before P6. A made-up day is committed and runs in CI; later the owner may run the same check locally on a recorded day that is never committed. | The fixture. |
| What a real day looks like (tick rate, gaps, late ticks) | **Unverified** (Zerodha) until something is recorded. The made-up day can only imitate what we expect. | Nothing; revisit after P6-3. |

## Design (proposed)

- A generator with a fixed seed writes one day: NIFTY spot and a few options, with a quiet minute,
  a late tick, a tick on a boundary and prints outside the session. The generated file is
  committed, so a change to the generator cannot silently change the test.
- The expected bars are committed, and checked once against an independent calculation.
- Features, intents and fills join the comparison in later phases.

## Files

- tests/golden_replay/test_day.py
- tests/golden_replay/day/ (input, expected bars, generator)
- .gitattributes (keep the files' line endings fixed)

Read first: CLAUDE.md ("Testing rules"), docs/design-spec.md 11; docs/decisions.md (51).

## Acceptance tests (must pass)

- **M2:** two replays give identical bars, and they equal the committed ones, on Windows and Linux.
- Replay with a restart in the middle gives the same bars.
- The fixture is marked made-up and holds no broker data.

Done when: pytest, ruff and mypy are clean on all CI jobs.
