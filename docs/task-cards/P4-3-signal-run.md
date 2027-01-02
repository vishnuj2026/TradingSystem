# P4-3: Signal-only run, checked against an independent calculation

Status: **built, 2 January 2027** (decision 110). For review; not yet run on stored history.
Needs: P4-1, P4-2.

Goal: every signal of the strategy over stored NIFTY50 history equals a separate calculation, with
no orders.

Read first: CLAUDE.md; design spec 5.8 and 8; cards P4-1 and P4-2; decisions 74, 80, 85 and 86;
`tools/check_features.py`.

Files to create or change: `src/trading/tools/run_signals.py`, `tests/test_run_signals.py`.

Do not change: contract files; the strategy and feature code (a difference is a finding, not a
reason to edit the check).

Requirements:
- Replays stored days through the engine, with the stored history as warm-up. Muhurat and drill days
  are left out (decision 74). Reads the store only; no network, no credentials.
- The expected list is computed by plain code in the tool that imports nothing from `features` or
  `strategies`: its own Supertrend from the stored bars, then the strategy's rules (cutoff, exit
  time, both sides, holes).
- Because there are no orders, a stand-in book in the tool treats every intent as filled at once and
  is the strategy's `PortfolioView`. Quantity is signed (BUY adds, SELL subtracts), so that a short
  is not ruled out (decision 106). No price is taken from it. Each entry gets a made-up
  instrument id that is the same in every run, and the book answers `option_type` for it.
- For a list of days the owner gives, it also prints the date and time of each flip: times only,
  no prices. The owner compares them with the chart.
- Prints counts, and the date and time of each difference. No price. Writes the signal list under
  `data/` only (private, not committed).
- Exit code 0 only if the two lists are equal: times, side, option type, entry or exit.

Acceptance tests (must pass):
- Made-up history: equal lists; a deliberately wrong strategy is reported with the time.
- Two runs give identical lists.
- Nothing is printed or logged that holds a price.

Done when: pytest, ruff and mypy are clean; the owner's run over stored history reports no
difference, and the owner has compared the flip times with the chart (M4 needs both).

## Needs first

P4-1, P4-2, the stored history on the owner's machine, and a calendar for the days run (from 2021).

## Unverified

- The chart comparison was made on four days, with the architect's calculation (decision 111).
  M4 still needs `run_signals` to match the separate calculation over the stored history.

- Both calculations are written here, from the same reading of the spec. Agreement does not show
  that the reading matches the owner's chart (decision 85).
- How long a run over years takes: `read_bars` reads a whole day and filters.

## Needs human review

- The stand-in book: it hides rejects, partial fills and delays, which P5 has to handle.
- Restart and missing-bar handling as seen in real stored holes (refused days).
