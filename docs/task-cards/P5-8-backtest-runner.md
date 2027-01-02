# P5-8: Backtest runner

Status: **DRAFT**, not complete. Its limits and fill rule were approved on 2 January 2027
(decisions 88 and 104). Written early, on 2 January 2027, to hold the
fill rule below (owner's instruction). The rest is drafted before Phase 5 starts. Nothing is built.
Needs: P5-1 to P5-6.

Scope: see P5-8 in docs/implementation-plan.md, design spec 8 and decisions 74 and 80. The fill
rule is carried out by the simulated broker (P5-4); this card states it because a backtest on
stored bars cannot work without it.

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
- Slippage is a config value per instrument class. Its value is not chosen.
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

- **No bid or ask.** Slippage is therefore an assumption, and its value is not chosen.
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
- **PnL** is in index points per lot, with rupees at the fixed policy lot in a second column
  (decision 102).
- Before 2024 the next expiry has no data on an expiry day: the report lists the days on which the
  expiry-day rule could not be tested (decision 102).

## Open

- **Option prices.** Stored history holds NIFTY50, INDIAVIX and SENSEX only, no option bars. An
  option cannot be filled until P5-7 (and A-1, D-1) gives option bars or modelled prices, which are
  labelled approximate.
- `OrderIntent` has `limit_price` but no trigger price, so a STOP order cannot be expressed. Adding
  one is a contract change, not in v1.
- A config field that names the days and the dataset of a run (decision 80).
- The switch for Muhurat and drill days (decision 74).
