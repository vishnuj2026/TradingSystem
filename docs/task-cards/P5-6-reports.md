# P5-6: Backtest reports

Status: **draft approved by the owner, 2 January 2027** (decision 113). Nothing is built.
Needs: P5-5; the stored orders of P5-3. It can be built on made-up records first.

Goal: a report from which the owner can check each trade by hand and see what the numbers do not
cover.

Read first: CLAUDE.md; docs/design-spec.md 5.14, 5.15 and 8; decisions 97, 99 and 102; card P5-8
(the data's limits).

Files to create or change: src/trading/reporting/metrics.py, reporting/backtest.py,
tests/test_metrics.py, tests/test_report.py.

Do not change: contract files.

Requirements:
- Reads the stored records of one run; writes HTML and Parquet under that run's folder.
- Equity curve, drawdown, Sharpe, Sortino, win rate, monthly and daily PnL, results by year.
- Trade log: for each trade the intent beside the resolved contract, signal bar, fill bar, fill
  price, slippage, costs and PnL.
- PnL in premium points per lot, with rupees at the fixed lot as a second column (decision 102),
  both before and after costs.
- Slippage is run as a grid of values, and all are reported side by side (decision 113). The
  report names the unit: premium points (the option's price) per side, not index points, and
  labels the values as assumptions (decisions 115 and 116).
- **Entries where the ATM strike chosen was not the nearest listed strike** (decision 114):
  their number, and how many at each distance in points. Nearest listed: of the listed strikes
  of that expiry and side, the one closest to spot, the lower of a tie. The resolver counts it
  (card P5-8).
- Settlements at expiry, counted and labelled (card P5-4).
- Entries cancelled for want of a fill in time are among the skipped entries (card P5-4).
- Labelled **approximate**; option history results say research only. Fills assumed from 1m bars.
- Counts: entries skipped by reason; unpriceable exits, results with and without them, flagged
  above 1% (decision 99); days the expiry-day rule could not be tested; disabled strategies and a
  FAILED run.
- The same records give the same report, byte for byte apart from the run id.
- A report holds prices from private data: it stays in `data/` and is never committed.

Acceptance tests (made-up records):
- Each metric matches a hand-worked value, including no trades and all losses.
- Every count and label above appears.
- Two builds of one run are equal.

Unverified: nothing about a broker.

Human review: no, except that the figures agree with the fills.

Open, for the owner:
1. The capital base for returns, Sharpe and Sortino, and the period (proposed: daily returns on a
   config capital, annualised over 252 days).
2. One trade = from flat to flat for a strategy and contract (proposed).
3. Charts: inline SVG with no new dependency (proposed).

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.
