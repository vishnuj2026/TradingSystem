# Automated Trading System: Implementation Plan

Version 0.1 (draft) | 21 December 2026 | Companion to the Core Engine Design Specification

## 1. Purpose and approach

This plan turns the design specification into phases, tasks and milestones. It builds the system in thin vertical slices. Each phase ends with something that runs and can be checked, so errors are found early and interfaces are tested before more code depends on them.

Three principles set the order:

- Build the backtester first. It needs the fewest external dependencies and exercises the whole pipeline.
- Start collecting market data early. Option data that was not recorded cannot be recovered, so the recorder runs in parallel with the core build.
- Add live trading last and slowly, behind explicit gates. The real order adapter is written only after paper trading is stable.

Section numbers (for example 5.9) refer to the design specification.

## 2. Assumptions

- One experienced developer working full time, Python 3.11 or later. Estimates change with team size, but not linearly.
- The first broker is still to be chosen (section 9). The second broker is added in phase 8.
- Storage is SQLite for operational data and Parquet for market data. Hosting is a local machine at first, then a small always-on VM for the recorder.
- Effort figures are rough ranges and should be re-estimated at the end of each phase.
- Scope is v1 as defined in the specification. The Greeks module and strategy selector are in the backlog (section 10).

## 3. Roadmap at a glance

| Phase | Name | Weeks | Milestone |
| --- | --- | --- | --- |
| 0 | Foundations | 1 to 2 | M0: skeleton runs in CI |
| 1 | Instruments and broker sessions | 2 to 3 | M1: instruments resolve, login automated |
| 2 | Market data core and history | 2 to 3 | M2: a replayed day is reproducible |
| 3 | Feature engine | 2 | M3: indicators verified |
| 4 | Strategy framework and Supertrend | 1 to 2 | M4: signals verified |
| 5 | Execution path and backtest | 3 to 4 | M5: first end-to-end backtest |
| 6 | Live data, paper trading and recorder | 2 to 3 | M6: full paper session |
| 7 | Live trading with the first broker | 3 to 4 | M7: first live trade at 1 lot |
| 8 | Second broker and failover | 3 | M8: failover proven |
| 9 | Extensibility and operations | 2 to 3 | M9: second strategy plugged in |

Build effort totals about 21 to 29 weeks, or roughly 5 to 7 months for one developer. The paper-trading period and the live ramp-up need calendar time and overlap with phases 7 to 9.

## 4. Parallel tracks

| Track | Work | When |
| --- | --- | --- |
| Data | Choose the source for historical underlying data. Decide the option data plan. Start the recorder and let data accumulate. | Source decision before phase 2. Pull the live feed adapter (P6-1) and a minimal recorder (P6-3) forward as soon as phase 2 is done, so data collection starts while phases 3 to 5 are built. |
| Operations and compliance | Get broker API keys, with read-only keys separate from trading keys if the broker issues them. Read each broker’s terms on automated login. Data storage: the accepted risk and its rules are decision 51. Check current exchange and broker rules for algorithmic and API trading (for example IP registration or strategy registration). Choose hosting, a secrets manager and backups. | Start in phase 0. Finish before phase 7. |
| Documentation | Adapter notes per broker, an operations runbook, and specification updates after each phase. | Continuous |

Pulling the recorder forward differs from section 12 of the specification, which starts it after phase 6. If you accept this plan, update that section.

## 5. Phase details

### Phase 0: Foundations (1 to 2 weeks)

**Objective:** a runnable skeleton with the project rules in place.

**Tasks**

- P0-1: repository and package layout (specification section 10), dependency management, formatting, linting and type checking, pytest, continuous integration.
- P0-2: immutable event types and the in-process event bus with ordered delivery.
- P0-3: configuration models, YAML loading, a secrets interface, and run-profile validation.
- P0-4: Clock interface with RealClock and SimClock, including timers.
- P0-5: trading calendar with per-exchange sessions, holidays and expiry rules loaded from versioned data files.
- P0-6: structured logging with run\_id and mode on every record.
- P0-7: composition root skeleton with fake components, and the command-line entry point.
- P0-8: secret scanning of the full history, merge commits included, in continuous integration.

**Milestone M0:** a toy loop driven by SimClock and a fake tick source passes events through the bus in continuous integration, and a determinism test shows the same input gives the same output.

### Phase 1: Instruments and broker sessions (2 to 3 weeks)

**Objective:** every instrument has one canonical ID, and the first broker can be logged into automatically.

**Tasks**

- P1-1: instrument and broker\_instrument tables, and the storage layer for operational data.
- P1-2: loader for the first broker’s instrument dump, covering NFO and, if supported, BFO, normalised to structured fields.
- P1-3: canonical ID builder, chain queries, versioned lot sizes, and permanent retention of expired contracts.
- P1-4: sanity checks, a daily refresh job, and refusal to start when the refresh fails.
- P1-5: session manager base class and the first broker’s session provider, with login, token handling, health events, audit log and secrets handling (section 5.18). Secrets are loaded by role, with the role in the name (DATA\_<broker>\_..., TRADING\_<broker>\_...), so a data feed cannot read trading keys (decision 28). Check whether the broker issues separate read-only credentials; without them the separation is by name only. **Human review.**
- P1-6: adapter notes document for the first broker.
- P1-7: cross-broker matching tested against a saved dump from a second broker, used as a fixture.
- P1-8: paper and live refuse to start unless the calendar covers the next 60 days (decision 36).
- P1-9: the fixed lot size policy in the config, refused by paper and live (decision 43).

**Milestone M1:** token to canonical ID to token round-trips for equities, the index and NIFTY options; the daily refresh runs; login and token refresh work with the first broker using a data-only code path.

### Phase 2: Market data core and history (2 to 3 weeks)

**Objective:** ticks become bars, state is held and journaled, and a stored day can be replayed.

**Tasks**

- P2-1: tick and bar models, and the bar builder (1m from ticks, higher timeframes from 1m, aligned to market boundaries).
- P2-2: hub with latest tick, bounded ring buffers, subscription registry and BarEvent publication.
- Storage rule for P2-3, P2-4 and P2-6 (decision 51): every stored tick and candle carries its source, one source can be purged, and stored data is never committed or redistributed. `BarEvent.source` is optional in the contract, so storage refuses a bar without it. Design item for P2-4: a bar built from two sources.
- P2-3: journal writer with asynchronous batches, and journal replay on restart.
- P2-4: Parquet storage layout and the end-of-day compaction job.
- P2-5: ReplayFeed driving SimClock.
- A-1 (pre-backtest task): audit of the owner's 2021 to 2026 NIFTY option data (decision 42).
- Design item (decision 41): the strike list of a historical backtest, and the snapshot id in its manifest.
- P2-6: historical importer with a validation report. Load at least 12 months of 1-minute NIFTY underlying data.
- P2-7: golden replay fixture of one recorded day.

**Milestone M2:** replaying a stored day twice gives identical bars; a restart from the journal gives identical state; the importer rejects bad data in tests.

### Phase 3: Feature engine (2 weeks)

**Objective:** indicators are computed once, shared, and only released when warm.

**Tasks**

- P3-1: feature base with warmup(), requires, and both incremental and vectorised implementations.
- P3-2: library with SMA, EMA, ATR (Wilder) and Supertrend, each checked against an independent reference implementation.
- P3-3: registry that merges strategy needs, de-duplicates keys, builds the dependency graph and requests timeframes from the hub.
- P3-4: warmup from stored history and journal, the readiness gate, and the session-reset flag for features such as VWAP. After a bus fault is reset in live, warmup gating re-opens before strategies act again.
- P3-5: FeatureEvent publication, the last-closed rule for slower timeframes, and startup validation of declared needs.

**Milestone M3:** incremental and vectorised results match over a year of data; Supertrend matches the reference; a strategy receives nothing until its features are ready.

### Phase 4: Strategy framework and Supertrend (1 to 2 weeks)

**Objective:** a pluggable strategy contract with one working strategy.

**Tasks**

- P4-1: Strategy base class, read-only Context, strategy loader and registry, parameter validation, and the exception isolation wrapper. Include the resume step: after a reset, and only after warmup gating re-opens, each strategy re-arms its own timers (decision 24; needs a contract change to Strategy).
- P4-2: Supertrend strategy per section 5.8, including time rules, expiry-day rule and exits by held instrument. Re-arm any strategy timers in the resume step; its square-off exit is a strategy time exit and stops while faulted (decision 25). The strategy exit time is a config value (proposed default 15:15, not checked against the broker's auto-square-off).
- P4-3: signal-only run on underlying data, with no orders, comparing every signal to an independent calculation.

**Milestone M4:** the signal list matches the independent calculation exactly, and a deliberately broken strategy is disabled without stopping the engine.

### Phase 5: Execution path and backtest (3 to 4 weeks)

**Objective:** the complete pipeline runs in backtest mode with realistic costs.

**Tasks**

- P5-1: contract resolver with AbsoluteStrike, AtmOffset and PremiumTarget, expiry rules, stale-spot rejection and ResolvedOrder.
- P5-2: risk engine with limits, quote sanity checks and the kill switch. While faulted or kill-switched, reject any order that does not reduce exposure; only cancels and flatten orders pass. The code that turns a kill-switch flatten request into orders is critical and uses held instrument ids, never the entry resolver. The end-of-day square-off safety net is a critical timer on this side that builds exits from held instrument ids on the flatten path, never through a strategy or the entry resolver (decision 25). The safety net sends only the held quantity minus working exit quantity, after cancelling stale working exits; a cancel not yet confirmed still counts as working. Its time is a config value (proposed default 15:20, later than the strategy exit, not checked against the broker's auto-square-off) (decision 27). **Human review.**
- P5-3: order manager with the state machine, idempotent tags, freeze-quantity slicing and persistence. While faulted or kill-switched, send only cancels and flatten orders, and reject any other order that does not reduce exposure, including orders approved before the fault. The code that turns a kill-switch flatten request into orders is critical and uses held instrument ids, never the entry resolver. The end-of-day square-off safety net is a critical timer on this side that builds exits from held instrument ids on the flatten path, never through a strategy or the entry resolver (decision 25). Every exit order is reduce-only: reject any order that would take a position past flat, counting working exit quantity. Marking an order as an exit may need a contract change (decision 27). **Human review.**
- P5-4: simulated broker with fill rules, slippage, a versioned cost table, expiry settlement and a margin check.
- P5-5: portfolio and PnL with attribution by strategy.
- P5-6: backtest reports with equity curve, drawdown, and a trade log showing the intent next to the resolved contract.
- P5-7: option data decision and import. If option history is unavailable, run on the underlying with modelled option prices and label the results approximate.
- P5-8: backtest runner that records config, data version and code version for each run. By default it leaves out Muhurat and disaster-recovery drill days, with a config switch to include them (decision 74).

**Milestone M5:** a deterministic Supertrend backtest over 6 to 12 months with costs applied and a full report; at least 10 trades hand-checked against raw data.

### Phase 6: Live data, paper trading and recorder (2 to 3 weeks)

**Objective:** run on live data without risk, and capture option data every session.

**Tasks**

- P6-1: first live feed adapter with normalisation, reconnect and health reporting.
- P6-2: paper profile using the live feed with the simulated broker filling from live quotes.
- P6-3: recorder profile with the subscription planner, window growth, daily chain snapshot, quality checks and compaction (section 5.17).
- P6-4: crash and restart tests using the journal, clock-sync checks and scheduled auto-start.
- P6-5: basic alerts to Telegram.

**Milestone M6:** one full paper session with no manual intervention, and the recorder passing its quality report for 5 consecutive sessions.

### Phase 7: Live trading with the first broker (3 to 4 weeks)

**Objective:** place real orders safely at minimum size.

**Tasks**

- P7-1: real order adapter with place, modify and cancel, the order update stream, status mapping and a dry-run mode. It has a separate order transport with its own allow-list (the market-data transport stays unable to place orders), and it checks that the contract is still listed before an order is placed, because to\_broker takes no date. **Human review.**
- P7-2: reconciliation of positions and orders, with mismatch handling.
- P7-3: kill switch end to end, covering the operator command, maximum loss trigger and flatten policy.
- P7-4: live safeguards: confirmation flag, small size caps, credential separation and a startup checklist.
- P7-5: timeout, retry and duplicate-order tests, and failure drills.
- P7-6: operations runbook for start, stop, daily checks and incidents.

**Live-readiness items** (decision 32), required before live is allowed to start, as part of P7-4. **Human review.**

- (a) Live refuses to start with a fake notifier; a real notifier is required.
- (b) In live, a clock reporter failure forces the event bus into the faulted state, so critical handlers (kill switch, journal) still run, instead of halting all dispatch. The backtest behaviour stays as it is.
- (c) A rejected session must not block the event loop: `ensure_valid` does its network check off the loop thread, and applies the state change and publishes events on the loop thread (the bus is single-threaded). **Due before feeds are wired**, so before paper and record, not only before live.

**Milestone M7:** the first live order at 1 lot is filled and reconciled; then 10 live trading days at 1 lot with no reconciliation mismatch and no unexplained reject.

### Phase 8: Second broker and failover (3 weeks)

**Objective:** prove the interfaces by adding a second broker without changing the engine.

**Tasks**

- P8-1: second broker’s instrument loader, session provider, feed adapter and order adapter.
- P8-2: failover manager with deduplication, volume baseline handling, hysteresis and gap fill.
- P8-3: routing policies (fixed, and primary with fallback) and the pre-submit mapping check.
- P8-4: chaos tests: kill the primary feed during a replayed day and compare bars, expire a session, and time out an order then retry.

**Milestone M8:** the chaos suite passes, and the second broker was added by writing adapters and config only. If engine modules had to change, rework the interfaces before moving on.

### Phase 9: Extensibility and operations (2 to 3 weeks)

**Objective:** make adding strategies and running the system routine.

**Tasks**

- P9-1: strategy template and guide, then a second simple strategy (for example an EMA cross) as the test of pluggability.
- P9-2: read-only dashboard and metrics.
- P9-3: parameter-study tooling with separate in-sample and out-of-sample periods.
- P9-4: backups, data retention, disk monitoring, and deployment as a supervised service.
- P9-5: update the specification, adapter notes and runbook to match what was built.

**Milestone M9:** the second strategy was added without touching engine code, the dashboard shows live state, and a backup restore has been tested.

## 6. Release gates

The day counts below are suggestions to adjust to your risk tolerance.

| Gate | Before | Criteria |
| --- | --- | --- |
| A | Starting paper trading | M5 met. Backtest is deterministic. Cost table checked against current charges. Data limitations are labelled in reports. |
| B | Going live | At least 20 trading days of paper with no unexplained rejects, crashes or data gaps. Paper signals match backtest signals. Kill switch drilled. Reconciliation tested. Live credentials separated. Runbook written. Live-readiness items of decision 32 done. Compliance checks done. Daily loss limit set to an amount you can afford. |
| C | Increasing size | At least 20 live trading days at 1 lot. No reconciliation mismatch. Slippage in line with paper. Every incident reviewed. Then increase in small steps. |
| D | Multi-broker live routing | M8 met. Second broker run in paper beside the first for at least 10 days. Fallback route tested live at 1 lot. |

## 7. Quality practices

**Definition of done for a task:** code reviewed (a self-review checklist if working alone), unit tests, typed and linted, interface contract tests where relevant, logs and metrics added, and the specification updated if behaviour changed.

**Test layers:** unit tests, golden replay, backtest versus paper parity, chaos and failure drills.

**Traceability:** every run records its config, data version and code version.

**Cadence:** a short demo at the end of each phase against its milestone, and a re-estimate of the remaining plan.

## 8. Risks and mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Historical and expired option data is hard to get | Option fills in backtests are approximate | Record from the first possible day, label modelled results, evaluate vendors early |
| Broker API, limits or authentication change | Adapters break | Thin adapters, contract tests, adapter notes with version history |
| Exchange or broker rules for algorithmic trading change | Cannot go live, or extra controls are needed | Check before phase 7, keep a compliance checklist, design for order tagging and IP requirements |
| Backtest fills are unrealistic | Live results diverge | Conservative slippage and costs, calibrate from paper and live, parity tests |
| Scope creep (Greeks, UI, more strategies) | Schedule slips | Backlog discipline and release gates |
| Single developer | Knowledge loss | Documentation, runbook, clean module boundaries |
| Recorder gaps or data loss | Missing history | Separate service, quality checks, backups, alerts |
| Live bug causes loss | Financial loss | Minimum size, kill switch, loss limits, staged gates, reconciliation |
| Automated login is blocked or unstable | Daily start fails | Manual fallback, alerts, test early in phase 1 |

## 9. Decisions needed before phase 1

- First and second broker.
- Historical data source and period (suggested: at least 12 months of 1-minute underlying data) and the option data plan.
- Hosting and operating system, and where the recorder runs.
- SQLite or Postgres at the start (suggested: SQLite).
- Whether the recorded layer keeps ticks, 1-minute bars or both (suggested: both at first).
- Live risk budget: maximum daily loss and lot cap.
- Team size and weekly time available, which re-baselines the schedule.

## 10. Backlog after v1

- Greeks and IV module, GreeksProvider and DeltaTarget, strategy selector, and portfolio Greeks limits.
- Multi-leg baskets with leg sequencing.
- More brokers and worker-process scaling.
- Parameter optimisation, richer reports and a fuller web interface.
