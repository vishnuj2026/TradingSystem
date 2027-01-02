# P3-5: FeatureEvent, slower timeframes and startup checks

Status: approved by the owner, 2 January 2027; built (decision 103); reviewed and approved (decision 104).
Needs: P3-3, P3-4.

Goal: strategies get each closed bar with the values that belong to it, the same in every run.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| **Bars of one boundary arrive one at a time**, shorter timeframe first, then by instrument id (decision 70). At 09:20 the 1m bar is published before the 5m bar, so a strategy triggered by it sees the 09:15 value of the 5m series. | **Decided (decision 89):** accepted and documented; v1 acts on the bars of its own signal timeframe. | Nothing. |

## Design (proposed)

- The engine takes `BarEvent` from the bus, **not critical** (decision 59 and design spec 4.5).
  For each bar it updates that series in dependency order and publishes one `FeatureEvent` with the
  values and `ready` flags of the series on that bar's (instrument, timeframe).
- A slower series is always given as its last closed value, never a forming one.
- The engine keeps only the last values of each series.
- At startup, everything a strategy declares is checked against the registry before the feed
  starts.

## Files

- src/trading/features/engine.py, src/trading/app/engine.py
- tests/test_feature_engine.py, tests/golden_replay/test_day.py (features join the comparison)

Read first: design spec 5.6, core/events.py (`FeatureEvent`), decisions 59, 70 and 81.

## Acceptance tests (must pass)

- Golden replay: two runs give identical feature events, and they equal committed ones.
- A 5m value does not change between 5m bars, and never comes from a forming bar.
- A failing feature does not stop the hub or the journal.
- A failing feature engine closes the readiness gate and raises an alert (decision 89).

Done when: pytest, ruff and mypy are clean.
