# P2-2: Market data hub

Status: built, 1 January 2027 (decisions 59 and 70). Not reviewed.
Needs: P2-1.

Goal: one place holds the session's market data and publishes closed bars.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| Late-tick grace | A config value added by this card; set after the lag is measured (decision 58). | Nothing in replay. |
| Bar rules | P2-1. | Everything. |
| Decision 32 (c): a rejected session must not block the event loop | Not needed for replay. **Due before any live feed is wired** (P6-1). | Nothing in this card. |
| Subscription caps and what a subscribe does | **Unverified** (Zerodha): 3,000 instruments a connection, 3 connections, never tried. | P6-1, P6-3. The planner is P6-3, not here. |

## Design (proposed)

- The hub is a **critical** subscriber (decision 59).
- The boundary timer calls `BarBuilder.close_due(boundary)` a grace period after the boundary.
- Subscription registry: `register_need(instrument, timeframe)`, union of all needs. The hub hands
  the set to a `FeedAdapter` given by the composition root; it imports no feed.
- Latest tick, a ring buffer of recent ticks and a ring buffer of closed bars per instrument and
  timeframe. Sizes are config values. Nothing is unbounded.
- Implements `MarketDataView`: `latest`, `recent`, `bars`, and `mid` (None without a fresh quote;
  the age limit is a config value, never the last traded price).
- Publishes `BarEvent`, lower timeframe first when several close at once, then in a fixed
  instrument order, so that runs repeat exactly.
- Boundary timers use `Clock.call_at(..., critical=True)` (decision 24).
- Every published bar has a `source`.

## Files

- src/trading/hub/hub.py
- src/trading/app/engine.py (wire the hub for replay; every subscription states `critical`)
- tests/test_hub.py, tests/test_engine.py
- docs/design-spec.md 5.5, if the order rule or criticality is decided
- Also touched: core/config.py (`HubConfig`), hub/bar_builder.py (`timeframe_length` made public),
  app/fakes.py (the replay's exchange), tests/test_config.py

Read first: CLAUDE.md, docs/design-spec.md 4.5, 5.5; docs/decisions.md (20, 21, 24).
Do not change: contract files. The hub imports core, instruments and storage only.

## Acceptance tests (must pass; fake clock, fake feed)

- Latest, recent and bars return the right values; buffers never exceed their size.
- `bars` returns closed bars only, oldest first.
- `mid` is None when there is no quote or it is stale.
- Needs from two callers subscribe each instrument once.
- Bar events arrive in the same order on two runs, including several closing at one instant.
- A bar closes by timer when no further tick arrives.
- The composition root test lists the new subscriptions.

Done when: pytest, ruff and mypy are clean.
