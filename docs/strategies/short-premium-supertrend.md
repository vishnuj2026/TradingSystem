# Short-premium Supertrend strategy (the owner's)

Status: **NOT SCHEDULED**, to be built after M5. Nothing is built.

## The owner's text

Received 2 January 2027, verbatim.

```text
Directional short-option strategy on NIFTY 50 (5m candles, Supertrend 10,3 + EMA 9).

SET 1 — Long bias (sells PE):
Entry when ALL of these are true on the last closed candle:
1. Close > Supertrend(10,3)
2. Close > EMA(9)
3. Close is above the HIGH of the most recent candle where Close crossed above Supertrend (breakout-candle high must be cleared — confirms the move has follow-through)
4. Time between 09:30 and 15:00
5. No PE position currently open (one position per side)
Action: SELL 1 lot current-week NIFTY PE, strike ≈ ₹35 premium (Find Strike, LTP lesser than 35), NRML, market price.

SET 2 — Short bias (sells CE):
Mirror of Set 1: Close < Supertrend, Close < EMA(9), and Close below the LOW of the most recent cross-below candle; after 09:30; no CE position open.
Action: SELL 1 lot current-week NIFTY CE, strike ≈ ₹35 premium.

Exit (both sets): Exit when the TRADED OPTION's own Supertrend(10,3) is crossed — i.e. the premium closes back above its Supertrend (for the sold leg). Note: this is a crossover EVENT (prev candle below + last candle above), so a premium that starts above its ST may not trigger it.

Universal Exit:
• Square off all positions at 15:13 daily
• On expiry day: exit at 14:58, or earlier if strategy P&L reaches −₹830
```

## What it needs that does not exist yet

Items 1 to 7 are the owner's list of 2 January 2027; the rest was found on reading the text.
"Today" says what the code and documents hold.

1. **Dynamic option series with warm-up.** Today the feature engine takes its series from the
   strategies' `needs` at startup and warms them up then. A series chosen while the run goes on
   cannot be added.
2. **A rule for a short with no price at an exit minute.** Today decision 99 closes such a contract
   at intrinsic value, which is a lower bound for a **long** option only. For a short it
   understates the cost of buying back. Until there is a rule, a bar replay refuses a strategy that
   sells to open (decision 104).
3. **A stop on non-expiry days.** The strategy has none (owner). Note that `OrderIntent` has no
   trigger price and STOP fills are not in v1 (decision 88).
4. **Premium selection by last price, with a maximum age of that price.** Today `PremiumTarget`
   matches on the bid/ask mid, "never the last traded price" (design spec 5.9), and is refused in a
   bar replay, which has no latest price at all (decisions 80 and 104). This needs a new strike
   rule or a contract change.
5. **`cross_high` and `cross_low` outputs on Supertrend, held until the next flip**, so that they
   survive a restart. Today the outputs are `value`, `trend` and `flipped`. State is rebuilt from
   the warm-up bars, so a value held since a flip older than those bars would be unknown.
6. **A re-entry rule after an exit.** The reference strategy (card P4-2) enters only on a flip.
7. **A counts-only measurement** of how often a strike with a last price under Rs 35 exists, by
   weekday and year. Not run. It would read the option history under the A-1 rules: read only,
   counts only, no price printed.

Found on reading the text:

8. **Warm-up on a weekly contract.** A series is ready only after the larger of the feature's own
   warm-up and `features.warmup_bars`, default 500 (decision 86): more than six full sessions of 5m
   bars. A weekly contract bought or sold near Rs 35 may not have that many, so the exit on the
   option's own Supertrend would never become ready. It needs its own warm-up rule.
9. **Product type.** The text says NRML. `OrderIntent` and the other contracts have no product
   field.
10. **Exits at 14:58 and 15:13.** Neither is the end of a 5m bar, and a strategy has no timers
    (card P4-1, open point 3). A 1m series among its needs, with a feature, would serve; card
    P4-2's refusal of a time that is not a bar end is for that strategy only.
11. **The expiry-day P&L stop (-Rs 830).** It needs the open position marked to the option's price
    during the day. A bar replay marks at 1m closes at best, and `day_pnl` is not built (P5-5).
12. **Margin for a short option.** The simulated broker's "simple margin check" (design spec 5.12)
    and the risk engine are not built; neither may assume that an order costs its premium.

## Questions for the owner, when it is scheduled

- Condition 3 cannot hold on the cross candle itself (its close is at or below its high), so the
  earliest entry is the next candle. Is that intended?
- Set 2 says "after 09:30" with no end. Is it 15:00, as in Set 1?
- On expiry day, may a new entry happen between 14:58 and 15:00, after the 14:58 exit? And after the
  P&L stop?
- "Strategy P&L": realised plus open, for the day, before or after charges?
- "LTP lesser than 35": the strike with the highest last price below Rs 35?
- A PE and a CE can be open together, since each exits on its own option's Supertrend. Is that
  intended?
- After a hole in the data, a crossover can be missed. Exit on the state (premium above its
  Supertrend) then, or wait for an event?
