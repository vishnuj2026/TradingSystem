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

As of 1 January 2027 (decisions 58 to 66). "Unverified" marks a Zerodha behaviour that has not
been tried on the real account. Build order: P2-6 step A, then P2-1.

| Order | Card | Status | Needs first | Open or unverified, blocks it | Waits on the owner |
|---|---|---|---|---|---|
| 1 | P2-6 step A, probe and fetch | run 1 January 2027 (decision 67) | none | **unverified:** whether past candles are revised | none |
| 2 | P2-1 bar builder | built, in review | none | none for the code; **unverified:** tick timestamps, delivery and cumulative volume | review |
| 3 | P2-2 hub | built, approved | P2-1 | none for replay | none |
| 4 | P2-3 journal | built, approved | P2-1, P2-2 | none for the code; **unverified:** volume after a reconnect | none |
| 5 | P2-4 Parquet and compaction | built, in review | P2-1, P2-3 | none for the code; **unverified:** broker candles to compare with | review |
| 6 | P2-5 replay feed | built, for review | P2-2, P2-3, P2-4 | P2-4's contract change | none |
| 7 | P2-7 golden replay | built, for review | P2-5 | **unverified:** what a real day looks like | none |
| 8 | P2-6 step B, import | approved | P2-4 for writing; parser and checker first | **unverified:** whether past candles are revised | verify the 2026 NSE holidays |
| any | A-1 data audit | approved; passes for research only (decision 97) | none | provenance and terms unknown; strikes only near spot | none |
| later | D-1 strike list design | note written, not approved | A-1 (done) | **unverified:** no past instrument dumps | approve the rule and four choices on the card |

P4-1 has an early DRAFT card, holding only the rule about missing bars (decision 71). P6-1 has one
too, holding the rule that a silent live feed is a gap in the journal (decision 79).

Decision 32 (c) is not needed by any Phase 2 card. It is due before P6-1 wires a live feed, which
the plan pulls forward to follow Phase 2.

## Phase 3 blockers

As of 2 January 2027. P3-1 to P3-3 are built and approved (decision 95); P3-4 and P3-5 are **built and
await review** (decision 103). M3 needs P3-4. M2 is not yet declared met.

| Order | Card | Needs first | Open or unverified, blocks it | Waits on the owner |
|---|---|---|---|---|
| 1 | P3-1 feature base | M2 | built, approved | none |
| 2 | P3-2 SMA, EMA, ATR, Supertrend | P3-1 | built, approved. **Unverified:** how the owner's chart seeds ATR and which band it compares; volume of live index ticks | compare flip times with the chart after the first week (decision 85) |
| 3 | P3-3 registry | P3-1, P3-2 | built, approved | none |
| 4 | P3-4 warm-up, readiness, missing bars | P3-1 to P3-3, P2-5 | built. **Not measured:** how many warm-up bars are enough (check_features now reports it) | review of the gate, restart and gap handling; run check_features |
| 5 | P3-5 FeatureEvent and slower timeframes | P3-3, P3-4 | built | review of the gate and failure handling |
| later | P4-1 missing bar (strategy side) | P3-4 | none (decision 87) | human review when built; N to revisit in paper trading |

P5-7 has a DRAFT card (option history import). P5-8 has an early DRAFT card: the rule for fills on stored bars and the option data's limits.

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
