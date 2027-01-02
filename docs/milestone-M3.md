# Milestone M3 checklist (Phase 3)

**M3 is not yet declared met.** Its three checks pass on made-up data, locally and in CI, and all
Phase 3 cards are reviewed and approved. The owner has also run the first on a year of stored
history. This is a snapshot of 2 January 2027.

M3 (implementation plan): "incremental and vectorised results match over a year of data; Supertrend
matches the reference; a strategy receives nothing until its features are ready."

As amended:
- The reference for Supertrend is an independent calculation in `tests/`, not the owner's chart
  (decision 85).
- No real strategy exists yet, so "a strategy receives nothing" is checked at the readiness gate
  that a strategy will be connected to (card P4-1).

## What is built

| Task | What it is | Commit |
|---|---|---|
| P3-1 feature base | one interface for the bar-by-bar and whole-series forms; `requires` and `warmup()` | 6724216 (contract c04ef94) |
| P3-2 library | SMA, EMA, ATR (Wilder), Supertrend; the local check tool | 3f81748 |
| P3-3 registry | parses needs, refuses wrong ones, each series computed once, dependency order | a009990 |
| P3-4 warm-up and readiness | warm-up from stored history, the gate, `bars_since_gap` | 21910ee |
| P3-5 FeatureEvent | one event per closed bar, slower timeframes, a failing feature | 25144a2 |
| since the review | one startup log line: days read and bars found per series | e3ff046 |

## What is verified

| M3 item | How it is checked |
|---|---|
| Incremental and vectorised results match | `test_features.py::test_incremental_equals_the_series_over_a_made_up_year` (**made-up** data) |
| Supertrend matches the reference | `test_features.py::test_supertrend_equals_the_reference` (exact fractions; trend and flips exact, values within 1e-15), `test_supertrend_worked_example`; the architect confirmed the worked example (decision 95). SMA, EMA and ATR are checked the same way |
| Nothing until ready | `test_feature_engine.py::test_a_strategy_gets_nothing_until_every_series_is_ready`, `test_ready_takes_the_larger_of_the_feature_and_the_configured_warmup`, `test_a_failing_feature_closes_the_gate_and_raises_one_alert` |

Also checked: the golden replay's feature events against a separate calculation and across two
runs; missing bars after a restart; warm-up from stored history in the engine (`test_engine.py`).

**CI** (read from GitHub's public API, 2 January; job logs not read): 63aeb3e, which holds all of
P3-1 to P3-5 and of P2, passed all four jobs (Ubuntu with Python 3.11 and 3.12, Windows with 3.12,
secret scan). So the golden replay has run on Linux and on 3.11. Commits after 63aeb3e are not pushed and have not run.

**Locally**, on Windows with Python 3.12, at e3ff046: 1798 tests passed with the gitleaks binary,
ruff and mypy clean.

## The owner's run on stored history

`tools/check_features.py` over the stored history, run by the owner (reported 2 January 2027; the
counts are the owner's, and no agent ran it).

- 250 days, 18,750 5m bars, 1 day left out.
- Incremental and whole-series forms: **0 bars differ** for sma(20), ema(20), atr(10) and
  supertrend(10,3).
- Warm-up: with 50 bars the Supertrend trend differs on 5 of 18,675 bars; with 100, 200 and 500
  bars, on none.

This is **one stored year, compared with itself**, not with the owner's chart (for four days
checked against the chart, see decision 111).

## What is unverified

- **The owner's chart:** how it seeds ATR and which band it compares (decision 85) is **verified
  on 10, 14, 28 and 30 December 2026** (decision 111). No other day has been checked.
- **Live volume:** index ticks may carry none; no v1 feature uses volume. Live bars have not been
  compared with broker history (decision 91).
- **In the engine:** no command passes stored history to a run, no strategy is connected to a gate,
  and `close_gate` has no caller (decision 103).
- Paper and live handling of a feature failure with an open position is not built (decision 104
  item 5).

## What the owner did

- Reviewed and approved the Phase 3 cards, with decisions 84 to 92, including the M3 reference (85),
  the warm-up rule (86), the missing-bar rule (87) and the boundary order (89).
- Reviewed and approved P3-1 to P3-3 (decision 95), and P3-4 and P3-5 (decision 104).
- Confirmed the calendar dates that warm-up depends on in part (decision 92; circulars not read).
- Pushed up to 63aeb3e.
- Ran `check_features` over the stored history (above).

## What the owner must do

Nothing here logs in or calls Zerodha.

1. After the first week of live data, compare flip times with the chart (decision 85). Card P4-3
   asks for an earlier comparison on stored days.
2. Decide whether M3 is met (and M2), and which commit gets the tag `m3`.

## Tag

None yet.
