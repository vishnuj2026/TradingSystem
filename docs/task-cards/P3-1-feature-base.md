# P3-1: Feature base

Status: **DRAFT**, not approved. Nothing is built.
Needs: M2.

Goal: one shape for every indicator, so that updating bar by bar and computing a whole series give
the same numbers.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| `Feature.requires` is a class-level tuple of names, so it cannot say "atr of *this* period" | Owner to decide: make it an instance property (**contract change**, proposed), or let Supertrend hold its own ATR (no change, ATR computed twice). | Supertrend's dependency. |
| The `Feature` contract has no whole-series method; the spec asks for both | Proposed: no contract change. Each library module has a plain function over a list of bars beside its class. | Nothing. |

## Design (proposed)

- `features/base.py`: shared code on top of `core.interfaces.Feature`: parameter checks, a bar
  counter, `is_ready` as "counter >= warmup()".
- All values are `Decimal`, in one explicit decimal context. Intermediate values are never rounded,
  so the two forms are equal exactly, not within a tolerance.
- A feature takes the bars of one instrument and one timeframe, in order. A bar that is not newer
  than the last one is refused.
- Names carry their parameters: `sma(20)`, `ema(20)`, `atr(10)`, `supertrend(10,3)`.
- A session-reset feature is reset by making a new instance; no reset method.
- No I/O, no hub, no clock; `features` imports `core` only.

## Files

- src/trading/features/base.py
- tests/test_feature_base.py
- docs/design-spec.md (and core/interfaces.py only if the contract change is approved)

Read first: CLAUDE.md, docs/design-spec.md 5.6, core/interfaces.py (`Feature`).

## Acceptance tests (must pass)

- A test feature gives identical output bar by bar and over the series.
- Not ready before `warmup()` bars, ready from it on.
- An older or repeated bar is refused and changes nothing.
- State is bounded: its size does not grow with the number of bars.

Done when: pytest, ruff and mypy are clean.
