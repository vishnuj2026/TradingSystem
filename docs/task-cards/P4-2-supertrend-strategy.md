# P4-2: Supertrend reference strategy (long options)

Status: **DRAFT**, 2 January 2027. Not approved. Nothing is built.
Needs: P4-1, including its open point 4.

Goal: the reference strategy of design spec 5.8, which **buys** options on the Supertrend of
NIFTY50, as a plug-in that only returns intents.

This is not the owner's short-premium strategy (`docs/strategies/short-premium-supertrend.md`, not
scheduled). Nothing here may stop that one from being added later (decision 105).

Read first: CLAUDE.md; design spec 5.7, 5.8 and 5.9; card P4-1; decisions 25, 27, 74, 85, 87, 93
and 104; `features/library/supertrend.py`; `core/types.py` (`InstrumentSpec`, `AtmOffset`).

Files to create or change: `src/trading/strategies/supertrend/`, `tests/test_supertrend_strategy.py`,
`tests/golden_replay/` (intents added to the made-up day), `config/example-backtest.yaml`,
`docs/design-spec.md` 5.8.

Do not change: contract files (the `Context` addition of P4-1 is made there); the Supertrend
feature.

## Requirements

### Parameters

All are checked at startup; a missing, unknown or wrong value refuses the start. Times are
Asia/Kolkata.

| Parameter | Value | Check |
|---|---|---|
| instrument | NSE:NIFTY50 | an index id |
| timeframe | 5m | one the hub builds |
| period, multiplier | 10, 3 | as the registry accepts |
| lots | 1 | whole number above 0 |
| expiry_rule | `weekly_nearest` | a known rule |
| strike rule | ATM (`AtmOffset(0)`) | |
| trade_both_sides | true or false | no default |
| entry_cutoff | 14:45 | before exit_time |
| exit_time | 15:15 | a bar end of the timeframe |
| bars_after_gap | 2 (N of card P4-1) | whole number, 0 or more |

The optional stop-loss percent on premium of spec 5.8 needs option prices. It is not in this card,
and a config that sets it is refused.

Need: the signal series with `supertrend(10,3)`, which brings `atr(10)`.

### Rules, on each closed bar of the signal series

Applied in this order. "Bar end" is the bar's `end_ts`.

1. **Exit time.** From the first bar ending at or after exit_time: exit everything held, and no
   entry for the rest of the day.
2. **Wrong side.** A held CE while `trend` is down, or a held PE while `trend` is up, is exited. It
   compares `trend`, not `flipped`, so a flip hidden by a hole is still acted on (decision 87).
3. **Entry**, only on a bar with `flipped`:
   - flipped to up: BUY CE.
   - flipped to down: BUY PE if `trade_both_sides`, else nothing.
   - not if the bar ends after entry_cutoff, or `bars_since_gap` < bars_after_gap, or that side
     is already held.

### Intents

- An entry is side BUY with a spec and no contract. The resolver picks the contract once (P5-1).
- An exit is side SELL of the **held `instrument_id`**, for the held lots. It never carries a spec.
- The strategy reads what it holds from `ctx.portfolio`, not from what it has asked for, so a
  rejected order leaves it flat and it does not retry on later bars.
- It is a strategy time exit and stops while faulted. The end-of-day safety net is P5-2's.

## Acceptance tests (must pass)

- Intents on a made-up series against hand-written expected intents: each flip, both settings of
  `trade_both_sides`, the cutoff (a bar ending at 14:45 may enter, the next may not) and the exit
  time.
- A held CE is exited when `trend` is down with no `flipped` on the bar (after a hole).
- Exits name the held instrument, even when spot has moved far.
- No entry while `bars_since_gap` < N; an exit on such a bar is sent.
- A flat book after a rejected entry sends nothing more until the next flip.
- Each parameter refusal, one test each.
- Golden replay: identical intents on two runs.

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.

## Needs first

P4-1, and its open point 4 (telling a held CE from a PE).

## Unverified

- The chart's ATR seeding and which band it compares (decision 85): flip times are not checked
  against the owner's chart.
- The broker's auto-square-off time, against 15:15 (and the safety net's 15:20).
- Volume and timing of live index bars (P6).

## Needs human review

- Exit intents (held instrument, never past flat), the cutoff and the exit time.
- Missing-bar handling, and what happens after a restart with a position held.
- `PortfolioView` shows positions, not working orders. Until an order fills, the strategy does not
  see it; the order manager must refuse a second order that would go past flat (P5-3).

## Open, for the owner

1. **A flip while entries wait, or a refused entry.** Rule 3 above proposes that it is not chased.
   Comparing `trend` for entries would re-enter on every bar after a rejected order.
2. **Expiry-day rule** ("below a configured days to expiry, use the next expiry"). A strategy has no
   calendar. Proposed: the resolver does it (P5-1), with the number in its config.
3. **Muhurat and drill days.** A strategy cannot know the session's kind. A backtest leaves them out
   (decision 74); paper and live need a rule before P6-2.
4. **An exit time that is not a bar end** would act up to one bar late. Proposed: refuse it (the
   table above).
