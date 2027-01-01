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
| M1 | P1-4 checks, refusal to start; scheduling later | approved except scheduling | P1-2, P1-3, P1-5, P1-10 (built) | scheduling: login automation, hosting, token persistence | none for what is built |
| waiting | P1-7 cross-broker matching | draft | P1-2, P1-3 | second broker (deferred) | choose it, supply its dump |

Not a Phase 1 blocker: A-1, the data audit (pre-backtest task).

## Phase 2 blockers

As of 1 January 2027. **All cards are DRAFT: none is approved.** "Unverified" marks a Zerodha
behaviour that has not been tried on the real account.

| Order | Card | Status | Needs first | Open or unverified, blocks it | Waits on the owner |
|---|---|---|---|---|---|
| 1 | P2-1 bar builder | draft | none | none for the code; **unverified:** tick timestamps, delivery and cumulative volume | late-tick rule |
| 2 | P2-2 hub | draft | P2-1 | none for replay | is the hub a critical subscriber |
| 3 | P2-3 journal | draft | P2-1, P2-2 | none for the code; **unverified:** volume after a reconnect | format; what to do with bars over a gap |
| 4 | P2-4 Parquet and compaction | draft | P2-1, P2-3 | contract change (`MarketDataStore`); **unverified:** broker candles to compare with | new dependency; shared market data folder; bar from two sources |
| 5 | P2-5 replay feed | draft | P2-2, P2-3, P2-4 | P2-4's contract change | what drives the clock; bar-only replay |
| 6 | P2-7 golden replay | draft | P2-5 | **unverified:** what a real day looks like | made-up day in place of a recorded one |
| 7 | P2-6 historical importer | draft | step A: none; step B: P2-4 | **unverified:** plan includes history, depth, range per request, index history, candle fields | run the probe and fetch; which 12 months; check that calendar |
| any | A-1 data audit | draft | none | provenance and terms unknown | where the data is |
| later | D-1 strike list design | draft | A-1 | **unverified:** no past instrument dumps | choose the rule |

P2-6 step A can run early: it needs only Phase 1 code, and its answers shape the rest of that card.
Decision 32 (c) is not needed by any Phase 2 card. It is due before P6-1 wires a live feed, which
the plan pulls forward to follow Phase 2.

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
