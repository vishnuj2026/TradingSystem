# Task cards

One card per task from docs/implementation-plan.md, named like `P0-2-event-bus.md`.
Write cards for a phase just before it starts.

## Phase 1 blockers

As of 30 December 2026 (decisions 33 to 47). All Phase 1 cards are DRAFT: none is approved.

| Order | Card | Needs first | Open or unverified, blocks it | Waits on the owner |
|---|---|---|---|---|
| 1 | P1-1 tables and storage | none | none | review the storage interface and record fields |
| 2 | P1-3 IDs and chain queries | P1-1 | none | review `from_broker` and `tick_size` |
| 3 | P1-6 adapter notes | none | none | approve the card |
| 4 | P1-2 dump loader | P1-1, P1-3, P1-6 | terms on storing the dump; BFO; HTTP client | redacted sample dump |
| 5 | P1-5 session manager | P1-6 | none for manual login (automated login is blocked) | real login |
| 6 | P1-4 daily refresh | P1-2, P1-3, P1-5 | hosting and operating system | none |
| any time | P1-8 calendar coverage guard | none | none | approve the card |
| waiting | P1-7 cross-broker matching | P1-2, P1-3 | second broker (deferred) | choose it, supply its dump |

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
