# Short-premium Supertrend strategy (the owner's)

Status: **NOT SCHEDULED**, to be built after M5. Nothing is built.

## The owner's text

**Not here yet.** The message of 2 January 2027 that asked for this file still held the placeholder
in place of the text, from "Directional short-option strategy" to the end of "Universal Exit". The
text goes here, verbatim. Nothing in this section was written or reconstructed by anyone else.

## What it needs that does not exist yet

The seven items are the owner's list of 2 January 2027. "Today" says what the code and documents
hold. None of it has been checked against the strategy text.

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
