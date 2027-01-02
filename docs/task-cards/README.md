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

As of 2 January 2027. P3-1 to P3-5 are built and approved (decisions 95 and 104). M3 is in
docs/milestone-M3.md and is not yet declared met; nor is M2.

| Order | Card | Needs first | Open or unverified, blocks it | Waits on the owner |
|---|---|---|---|---|
| 1 | P3-1 feature base | M2 | built, approved | none |
| 2 | P3-2 SMA, EMA, ATR, Supertrend | P3-1 | built, approved. **Unverified:** how the owner's chart seeds ATR and which band it compares; volume of live index ticks | compare flip times with the chart after the first week (decision 85) |
| 3 | P3-3 registry | P3-1, P3-2 | built, approved | none |
| 4 | P3-4 warm-up, readiness, missing bars | P3-1 to P3-3, P2-5 | built, approved. **Not measured:** how many warm-up bars are enough (check_features reports it) | run check_features |
| 5 | P3-5 FeatureEvent and slower timeframes | P3-3, P3-4 | built, approved | none |
## Phase 4 blockers

As of 2 January 2027. All three cards are drafts; nothing is built. M4: the signal list matches an
independent calculation exactly, and a broken strategy is disabled without stopping the engine.

| Order | Card | Needs first | Open or unverified, blocks it | Waits on the owner |
|---|---|---|---|---|
| 1 | P4-1 strategy base, context, loader | Phase 3 (done) | none unverified blocks it | approve the card and the `on_resume` contract change; open points 1 to 5 (disabled strategy with a position, backtest status, timers, CE or PE of a held contract, `bars_since_gap`) |
| 2 | P4-2 Supertrend strategy | P4-1 and its open point 4 | **unverified:** the chart's ATR seeding and band; the broker's auto-square-off time | approve; entry only on a flip; expiry-day rule; Muhurat in paper and live; exit time on a bar end |
| 3 | P4-3 signal run and check | P4-1, P4-2, stored history | **unverified:** that both calculations read the spec as the owner's chart does | approve; run it; compare some flips with the chart |

**Human review in Phase 4:** missing-bar handling, restart and the resume step, exits and their
instrument ids, intent ids, and what happens to an open position when features or a strategy fail.
Nothing in Phase 4 sends an order, changes risk limits or the kill switch, reconciles, or reads a
credential.

## Later cards, drafted early

| Card | Holds | Needs first |
|---|---|---|
| P5-2 risk engine (draft) | decision 104 item 5 | P5-1, P5-5; **human review**; before paper |
| P5-3 order manager (draft) | decision 104 item 5 | P5-1, P5-2; **human review**; before paper |
| P5-7 option history import (approved) | decisions 97 to 101 and 104 | its contract change; first one weekly zip, measured |
| P5-8 backtest runner (draft) | fill rule and option data limits | P5-1 to P5-6 |
| D-1 strike list (approved note) | decision 104 item 2 | none |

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
