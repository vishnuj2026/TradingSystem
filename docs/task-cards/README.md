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
| 2 | P3-2 SMA, EMA, ATR, Supertrend | P3-1 | built, approved. **Verified on four days:** how the owner's chart seeds ATR and which band it compares (decision 111). **Unverified:** volume of live index ticks | compare flip times with the chart after the first week (decision 85) |
| 3 | P3-3 registry | P3-1, P3-2 | built, approved | none |
| 4 | P3-4 warm-up, readiness, missing bars | P3-1 to P3-3, P2-5 | built, approved. **Not measured:** how many warm-up bars are enough (check_features reports it) | run check_features |
| 5 | P3-5 FeatureEvent and slower timeframes | P3-3, P3-4 | built, approved | none |
## Phase 4 blockers

As of 2 January 2027 (decision 105). M4: the signal list matches an independent calculation
exactly, the owner has compared flip times with the chart, and a broken strategy is disabled without
stopping the engine.

| Order | Card | Needs first | Open or unverified, blocks it | Waits on the owner |
|---|---|---|---|---|
| 1 | P4-1 strategy base, context, loader | Phase 3 (done) | none unverified blocks it | approved (decisions 107 and 108) |
| 2 | P4-2 Supertrend strategy | P4-1 | **unverified:** the broker's auto-square-off time (the chart's ATR seeding and band: verified on four days, decision 111) | built; review it (decision 109) |
| 3 | P4-3 signal run and check | P4-1, P4-2, stored history | **unverified:** that both calculations read the spec as the owner's chart does | built; review it (decision 110), run it (four days of flips already match the chart, decision 111) |

**Human review in Phase 4:** missing-bar handling, restart and the resume step, exits and their
instrument ids, intent ids, and what happens to an open position when features or a strategy fail.
Nothing in Phase 4 sends an order, changes risk limits or the kill switch, reconciles, or reads a
credential.

## Phase 5 blockers

As of 2 January 2027 (decision 112). All cards but P5-7 are drafts; nothing is built. M5: a
deterministic Supertrend backtest over 6 to 12 months with costs and a full report, at least 10
trades hand-checked against raw data.

| Order | Card | Needs first | Open or unverified, blocks it | Waits on the owner |
|---|---|---|---|---|
| 1 | P5-1 contract resolver | Phase 4, D-1 | tag limit **unverified** | spot instrument, replay candidates, tie, exits, tag |
| 2 | P5-5 portfolio and PnL | P5-1; P5-4 for fills | none unverified blocks it | average cost, day PnL |
| 3 | P5-4 simulated broker | P5-1 | **unverified:** cost rates, freeze quantities, margin, settlement | rates and sources, slippage, margin |
| 4 | P5-2 risk engine | P5-1, P5-4, P5-5 | **unverified:** freeze quantities, rate limits, margin, auto-square-off | limits, flatten or wait, scope, operator command |
| 5 | P5-3 order manager | P5-1, P5-2, P5-4, P5-5 | **blocked:** the broker's tag limit is not in the adapter notes | tag, async in replay |
| 6 | P5-6 reports | P5-3, P5-5 | none | capital base, trade definition |
| apart | P5-7 option history import (approved) | its contract change | first one weekly zip, measured; disk size and parse time | none |
| 7 | P5-8 backtest runner | P5-1 to P5-6; P5-7 for real data | **unverified:** run time and memory | mid-day subscription, exit wait, M5 months |

P5-2 and P5-3 share the safety net and the flatten path and are best reviewed together.

**Human review in Phase 5:** all of P5-2 and P5-3; lot size, quantity and exits (P5-1); fill
bookkeeping and restart (P5-5); fill rules and cost table (P5-4); unpriceable exits and the
short-strategy refusal (P5-8). Nothing in Phase 5 places a real order or reads a credential.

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
