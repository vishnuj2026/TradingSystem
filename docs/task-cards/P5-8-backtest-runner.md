# P5-8: Backtest runner

Status: **DRAFT**, for the owner. Its limits and fill rule were approved on 2 January 2027
(decisions 88 and 104), and the draft on 2 January 2027 (decision 113). Nothing is built.
Needs: P5-1 to P5-6, and P5-7 for a run on the option history.

Goal: one command that runs the whole pipeline over stored days, the same way every time, and
records what it ran on.

Read first: CLAUDE.md; docs/design-spec.md 5.4, 5.14 and 8; decisions 43, 64, 74, 80, 88, 97 to
102, 104 to 106 and 112; cards D-1, P5-4 and P5-7.

Files to create or change: src/trading/tools/run_backtest.py, core/config.py, app/engine.py,
feeds/replay.py (see Open), execution/resolver.py, tests/test_resolver.py, tests/test_run_backtest.py, tests/test_replay.py,
tests/golden_replay/, config/example-backtest.yaml.

Do not change: contract files.

Requirements:
- Config names the days, the dataset, the fill delay, slippage and the strategies (decision 80).
- Builds through `build_engine` only, in backtest, with no credentials. Supplies the portfolio and
  the option_type lookup, including for synthesised records (decision 112).
- Instruments and chain as of each day, expired contracts included.
- Muhurat and drill days are left out, with a switch (decision 74).
- **2026 is the holdout** (decisions 34 and 64): a run that includes it is refused unless the
  command says so, and the report records that it did.
- Writes a manifest: config, dataset_id or snapshot id, excluded files, row rules, strike rule,
  lot size policy, calendar and code versions.
- A run with a disabled strategy goes to the end and is marked FAILED (decision 105).
- The refusals for short strategies below.
- **A subscription takes effect at once** (decision 113): a contract chosen during the day gets
  the bars that end after the subscription time, and none ending at or before it.
- Slippage is run as a grid, 0.5, 1 and 2 **premium points** per side (points of the option's
  price, not of the index; decisions 113, 115 and 116), and all are reported.
- **A second grid on `fill_delay_bars`, 0 and 1**, both reported (owner, 2 January 2027): a fill at
  the open of the decision minute is optimistic. Proposed: the two grids are crossed, so each
  slippage value is run at each delay, six results. With a 2-minute entry wait, delay 1 leaves one
  bar that can fill an entry, so it also skips more entries.
- **The maximum wait of an entry for a fill is chosen here** (decision 114; proposed 2 minutes).
  Beyond it the order is cancelled and counted as a skipped entry (card P5-4).
- **ATM not the nearest listed strike** (decision 114): the resolver keeps a counter of entries
  resolved by AtmOffset whose ATM is not the nearest listed strike, by distance. The runner
  writes it with the run's records for the report (card P5-6). No contract change.
- **M5 trades a fixed 65 units a lot for every expiry** (owner, 2 January 2027). It is a research
  assumption, not the lot of the day: the manifest records it and every report labels it.
- Each run starts with an empty portfolio: its fills are scoped to its `run_id` (card P5-5).

## Fills on stored bars

**A replay of stored bars gives no latest price or mid** (decision 80): the hub's `latest` and
`mid` are empty, and there are no ticks. So fills must come from bar prices.

Approved (decision 88); **human review** when built, since it decides what every backtest result
means:

| Order | Fills on | Price |
|---|---|---|
| MARKET | the first 1m bar of the instrument that starts at or after the end of the signal bar | its open, moved against the order by the slippage, then rounded to the tick against the order |
| LIMIT | the first such bar that trades through the limit (buy: low below it; sell: high above it) | the limit, or the open if that is better; no slippage |
| STOP | not in v1: waits for a trigger price on `OrderIntent` | (proposed then: the first bar that reaches the stop, at the stop or the open if worse, then slippage) |

- `fill_delay_bars` (config, default 0) moves the first bar that may fill that many 1m bars
  later. Every strategy evaluation also runs at delay 1.
- Never on the signal bar. A 1m bar is published after it ends, so the fill is reported then, at
  that bar's open price.
- A minute with no bar: the order waits for the next one. An order not filled when the session
  closes is cancelled; nothing fills on a later day.
- Slippage is a config value per instrument class, in premium points (decision 116).
- When a bar carries `last_bid` and `last_ask` (our own recorded option bars, not broker history),
  the spread can replace the assumed slippage. Which applies is recorded in the run's report.
- The report labels a bar-based run: fills are assumed from 1m bars.

## What else has no price in a bar replay

Each needs the last closed 1m bar in place of `latest`, decided in its own card:

- P5-1: the spot for an ATM strike and the stale-spot rejection. `PremiumTarget` needs a mid, so it
  is refused in a bar replay.
- P5-2: quote sanity checks (no quote, wide spread).
- P5-5: marking open positions.

## The option data's limits (A-1; decisions 97 to 102)

- **No bid or ask.** Slippage is therefore an assumption: the grid above, in premium points.
- **Every backtest report is labelled approximate**, whatever its bars, and says that results on
  the option history are research only and never the only basis for live money (decision 97).
- **Unpriceable exits** (decision 99, **human review** when built): a held contract with no row at
  an exit minute is never given an invented price. It is closed at intrinsic value from the stored
  spot, counted, and results are reported with and without such trades. A run with more than 1%
  unpriceable is flagged. An entry with no row at the decision time is skipped and counted. A
  strategy that can leave the data's window is refused at startup.
  - Intrinsic value is a lower bound for a **long** option only. For a short one it understates
    the cost of buying back, so PnL would be too high. **In a bar replay the backtester refuses a
    strategy that sells to open**, until the owner chooses a rule for short exits (decision 104).
    Also (decision 105): a strategy that **declares** it sells to open is refused at startup, and
    the first SELL that would open or enlarge a short ends the run as FAILED, as a backstop.
  - That check lives in the backtest runner only. No contract, simulated broker, portfolio or report
    may assume a long position (decision 106).
  - This replaces "the order waits for the next one" below only for exits; how long an exit waits
    before it is unpriceable is decided with this card.
- **PnL** is in premium points per lot (decision 116), with rupees at the fixed policy lot in a second column
  (decision 102).
- Before 2024 the next expiry has no data on an expiry day: the report lists the days on which the
  expiry-day rule could not be tested (decision 102).

## Limits the backtest report lists (owner, 2 January 2027)

Beside the labels above, the report's list of limits says:

- **A run restarted after an expiry, with no spot bar of that day, fails**: the settle step has
  nothing to settle the held contract against, and does not guess (card P5-4).
- **The exercise STT is unchecked**: no contract note has confirmed the rate on an option bought
  and exercised (`docs/cost-table-nifty-options.md`).

## Acceptance tests (made-up data)

- A golden replay: one made-up day gives identical bars, features, intents, orders, fills and
  report twice.
- A bar replay: never a fill on the signal bar; a contract chosen mid-day fills on its next bar.
- No bar ending at or before the subscription time is delivered, and two such runs are equal.
- An entry with no bar within the wait is counted as skipped.
- A made-up day where the ATM traded strike is not the nearest listed one is counted with its
  distance.
- The left-out days, the holdout refusal, the short-strategy refusal and the FAILED mark.
- The manifest holds every field above.

Milestone M5 is the owner's run: 6 to 12 months within 2024 (only its expiries are imported) of the Supertrend with costs and the full report,
at least 10 trades hand-checked against the raw data. Agents do not run it on the stored data.

Unverified: the option data's provenance and terms; run time and memory over many days (card
P5-7: `read_bars` reads every partition of a day).

Human review: the fills, unpriceable exits and the refusals.

## Open, for the owner

1. How long an exit waits for a bar before it is unpriceable (decision 99).
2. Which months of 2024 M5 uses (6 to 12).
3. Option prices come from P5-7 only; modelled prices are not planned. Without it only made-up
   data can be run.
4. `OrderIntent` has `limit_price` but no trigger price, so a STOP cannot be expressed in v1.

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.
