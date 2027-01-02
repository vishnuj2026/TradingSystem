# P3-3: Feature registry

Status: **approved (decision 84); built 2 January 2027, approved (decision 95)** (decision 94).
Needs: P3-1, P3-2.

Goal: each series is computed once, whoever asks for it, and a wrong request stops the start.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| The dependency contract (P3-1) | **Decided (decision 84).** | Nothing. |

## Design

- `features/registry.py` takes the `Need`s of all strategies and builds one instance per
  (instrument, timeframe, feature with parameters), keyed with `types.feature_key`.
- A name is parsed strictly. An unknown feature, a wrong number of parameters or a non-positive
  one is refused before anything runs.
- Dependencies are added to the graph and ordered, so `atr(10)` updates before `supertrend(10,3)`.
- It returns the (instrument, timeframe) pairs. The composition root registers them with the hub
  (`register_need`), before the first tick; `features` does not import the hub.

## Files

- src/trading/features/registry.py
- tests/test_registry.py

Read first: design spec 5.6, core/types.py (`Need`, `feature_key`), hub/hub.py (`register_need`).

## Acceptance tests (must pass)

- Two strategies asking for the same series share one instance.
- `supertrend(10,3)` brings `atr(10)`, updated first.
- Each kind of wrong name is refused with a message naming the feature.

Done when: pytest, ruff and mypy are clean.
