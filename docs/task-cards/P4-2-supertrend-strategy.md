# P4-2: Supertrend strategy

Status: **DRAFT**, 2 January 2027. Not approved. Nothing is built.
Needs: P4-1.

Goal: the strategy of design spec 5.8 as a plug-in that only returns intents.

Read first: CLAUDE.md; design spec 5.7 and 5.8; card P4-1; decisions 25, 27, 85, 87 and 93;
`features/library/supertrend.py`; `core/types.py` (`InstrumentSpec`, `AtmOffset`).

Files to create or change: `src/trading/strategies/supertrend/`, `tests/test_supertrend_strategy.py`,
`tests/golden_replay/` (intents added to the made-up day), `config/example-backtest.yaml`,
`docs/design-spec.md` 5.8.

Do not change: contract files (the `Context` addition of P4-1 is made there).

Requirements:
- Parameters: instrument (NSE:NIFTY50), timeframe (5m), period (10), multiplier (3), lots (1),
  expiry rule (`weekly_nearest`), strike rule (ATM), `trade_both_sides`, entry cutoff (14:45), exit
  time (15:15), N (2). All checked at startup. Times are Asia/Kolkata.
- Need: `supertrend(10,3)` on the signal series (it brings `atr(10)`).
- Flip to up: BUY CE. Flip to down: BUY PE if `trade_both_sides`, else no entry. Entry intents carry
  a spec, never a contract.
- A position whose side differs from `trend` is exited **by its held `instrument_id`**, then the
  entry rule follows. Compare `trend`, not `flipped` (decision 87).
- No entry on a bar ending after the cutoff, or while `bars_since_gap` < N.
- On the first bar ending at or after the exit time, exit everything held. This is a strategy exit:
  it stops while faulted. The safety net is P5-2's, not this card's.
- At most one open position per side.
- A parameter the strategy cannot honour is refused at startup: the optional stop-loss on premium
  needs option prices and is not in this card.

Acceptance tests (must pass):
- Intents on a made-up series against hand-written expected intents: each flip, both settings of
  `trade_both_sides`, the cutoff, the exit time, a held position after a hole.
- Exits name the held instrument, even when spot has moved far.
- No entry in the first two bars after a hole; an exit there is sent.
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

- Exit intents (held instrument, reduce-only), the cutoff and exit time.
- Missing-bar handling and what happens after a restart with a position held.

## Open, for the owner

1. **A flip while entries wait, or a refused entry.** Proposed: enter only on a bar with `flipped`;
   a flip lost inside a hole or a waiting time is not chased. Comparing `trend` for entries instead
   would re-enter on every bar after a rejected order.
2. **Expiry-day rule** ("below a configured days to expiry, use the next expiry"). A strategy has no
   calendar. Proposed: the resolver does it (P5-1), with the number in its config.
3. **Muhurat and drill days.** A strategy cannot know the session's kind. A backtest leaves them out
   (decision 74); paper and live need a rule before P6-2.
4. An exit time that is not a bar end acts up to one bar late. Proposed: refuse such a value.
