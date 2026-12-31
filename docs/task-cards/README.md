# Task cards

One card per task from docs/implementation-plan.md, named like `P0-2-event-bus.md`.
Write cards for a phase just before it starts.

## Phase 1 blockers

As of 30 December 2026 (decisions 33 to 52).

| Order | Card | Status | Needs first | Open or unverified, blocks it | Waits on the owner |
|---|---|---|---|---|---|
| 1 | P1-6 adapter notes | done | none | none | none |
| 2 | P1-8 calendar coverage guard | done | none | none | none |
| 3 | P1-1 tables and storage | done | none | none | none |
| done | P1-3 IDs and chain queries | done | P1-1 | none | none |
| done | P1-9 lot size policy | done | none | none | none |
| done | P1-5 session manager | done | P1-6 | none | real login (needs P1-10) |
| done | P1-10 login command | done, in review (snapshot is the default) | P1-5, P1-2 | none | review |
| done | P1-2 dump loader | done, in review | P1-1, P1-3, P1-6 | none | review; reject threshold |
| M1 | P1-4 checks, refusal to start; scheduling later | built except scheduling; review | P1-2, P1-3, P1-5, P1-10 (built) | scheduling: login automation, hosting, token persistence | none for what is built |
| waiting | P1-7 cross-broker matching | draft | P1-2, P1-3 | second broker (deferred) | choose it, supply its dump |

Not a Phase 1 blocker: A-1, the data audit (pre-backtest task).

## Card template

```
# P0-2: In-memory event bus

Goal: one sentence.
Read first: CLAUDE.md, docs/design-spec.md section 4.5, src/trading/core/interfaces.py (EventBus)
Files to create or change: src/trading/core/bus.py, tests/test_bus.py
Do not change: contract files (types.py, events.py, models.py, interfaces.py)

Requirements:
- ...

Acceptance tests (must pass):
- ...

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.
```
