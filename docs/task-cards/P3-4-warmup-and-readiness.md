# P3-4: Warm-up, the readiness gate and missing bars

Status: approved by the owner, 2 January 2027; built (decision 103); reviewed and approved (decision 104).
Needs: P3-1 to P3-3, P2-5.

Goal: a strategy gets no value that is not warm, and is told when bars are missing.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| **The hub takes stored bars of the clock's day only** | So warm-up from stored history is impossible today. Proposed: a new hub method (below); not on `MarketDataView`, so no contract change. | Warm-up. |
| How many bars to warm up with | **Decided (decision 86):** the larger of `warmup()` and a config value, default 500, about 7 sessions of 5m bars. Startup refuses more than the hub's `closed_bars`. See "Why not 50". | Nothing. |
| Muhurat and drill days in warm-up | **Decided (decision 86):** left out of warm-up and of backtests. | Nothing. |
| Days with no stored bars (refused or unexplained days, decision 69) | Proposed: warm up across them, count them and warn once with the dates. | Nothing. |
| Today's bars before a restart, if there is no journal | Only stored history of earlier days exists. Broker backfill needs P6. | Warm-up after a restart without a journal. |
| No calendar before 2021 | A run starting at the first days of 2021 is not ready until enough bars arrive. | Nothing. |

## Design (proposed)

**Order at start:** the composition root reads the stored 1m bars of the sessions before today from
`MarketDataStore`; the hub loads them; the hub restores today's journal; the feature engine warms
from `hub.bars`; then the feed starts.

**`MarketDataHub.load_history(bars)`:** takes 1m bars of days before the clock's day, oldest
first, builds the higher timeframes with its own `BarBuilder` per session, and keeps them like any
closed bar. It publishes nothing, is not given to `on_closed`, and refuses to run after the first
tick or after `restore`.

**Readiness:** a strategy gets nothing until every series it needs is ready. After a fault is reset
in live, the gate closes again until they are ready with no missing bar.

**Why not 50:** ATR and Supertrend depend on where they started, and the trend is a state. A run
warmed with 50 bars each morning and a backtest that runs on for a year can disagree near a flip.
How many bars are enough on NIFTY is **not measured**. The card's check measures it.

**A missing bar** (decisions 71 and 87; the strategy's side is in card P4-1). The engine compares each
bar's start with the previous bar's end, using the calendar's sessions and pauses. If bars are
missing it keeps computing across the hole, and every feature of that series gives one more output,
`bars_since_gap` (an int: 0 on the first bar after a hole, counting up). `FeatureValue` allows an
int, so this is **no contract change**. Before any hole it counts from the first bar the engine
took. Warm-up uses the same comparison, so a hole in history or from a restart shows.

Not seen this way: a feed outage while the process is up, where a bar is built from only part of
its ticks (P6).

## Files

- src/trading/features/engine.py
- src/trading/hub/hub.py (`load_history`), src/trading/app/engine.py (the order above)
- src/trading/core/config.py (warm-up bars)
- tests/test_feature_engine.py, tests/test_hub.py, tests/test_engine.py

Read first: design spec 5.5, 5.6 and 6 ("Startup order"); decisions 60, 69, 71, 74, 80.

## Acceptance tests (must pass)

- **M3:** a strategy receives nothing until its features are ready.
- History loaded through the hub equals the same days replayed, on every timeframe, and publishes
  nothing.
- A run warmed from history gives the same values as one that ran through those days, for the same
  warm-up length.
- A restart in the middle of a day: `bars_since_gap` is 0 on the first bar after the hole, on each
  timeframe that lost a bar, and nowhere else. A night, a weekend, a holiday and a pause are not
  holes.
- Fewer stored bars than needed: not ready, and one warning with the counts.
- A warm-up longer than the hub's `closed_bars` refuses startup.
- Muhurat and drill days are in no warm-up.
- The owner's local check prints, for some warm-up lengths, on how many 5m bars of stored NIFTY 50
  the trend differs from a continuous run. Counts only.

Done when: pytest, ruff and mypy are clean. The restart and gate parts need human review.
