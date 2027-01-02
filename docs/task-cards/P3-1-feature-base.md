# P3-1: Feature base

Status: **approved (decision 84); built 2 January 2027, approved (decision 95).**
Needs: M2.

Goal: one shape for every indicator, so that updating bar by bar and computing a whole series give
the same numbers.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| `Feature.requires` was a class-level tuple of names | **Decided (decision 84):** an instance property (**contract change**), so `supertrend(10,3)` returns `("atr(10)",)`. | Nothing. |
| The `Feature` contract has no whole-series method; the spec asks for both | Proposed: no contract change. Each library module has a plain function over a list of bars beside its class. | Nothing. |

## Design

- `features/base.py`: shared code on top of `core.interfaces.Feature`: parameter checks, a bar
  counter, `is_ready` as "counter >= warmup()".
- All values are `Decimal`. Both forms use the same decimal context and same order of operations,
  so both forms match exactly (decision 90).
- A feature takes the bars of one instrument and one timeframe, in order. A bar that is not newer
  than the last one is refused.
- Names carry their parameters: `sma(20)`, `ema(20)`, `atr(10)`, `supertrend(10,3)`.
- A session-reset feature is reset by making a new instance; no reset method.
- No I/O, no hub, no clock; `features` imports `core` only.

## Files

- src/trading/features/base.py
- tests/test_feature_base.py
- docs/design-spec.md, core/interfaces.py (the `requires` property)

Read first: CLAUDE.md, docs/design-spec.md 5.6, core/interfaces.py (`Feature`).

## Acceptance tests (must pass)

- A test feature gives identical output bar by bar and over the series.
- Not ready before `warmup()` bars, ready from it on.
- An older or repeated bar is refused and changes nothing.
- State is bounded: its size does not grow with the number of bars.

Done when: pytest, ruff and mypy are clean.
