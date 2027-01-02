# P5-2: Risk engine and kill switch

Status: **DRAFT**, not complete. Written early, on 2 January 2027, to hold decision 104 item 5. The
rest is drafted before Phase 5 starts. Nothing is built.
Needs: P5-1, and P5-5 for positions.

Scope: P5-2 in docs/implementation-plan.md, design spec 5.10, decisions 23, 25 and 27. All of it is
**human review**.

Selling to open must not be ruled out (decision 106): reducing exposure is judged against the
signed position, not by the order's side.

## A feature-engine failure with an open position (decision 104 item 5)

- In paper and live, when features fail and a position is open, the account goes **reduce-only**:
  only cancels and orders that reduce exposure pass, and working entry orders are cancelled.
- There is a way to **flatten**, or a protective stop, that does not depend on features: the flatten
  path builds exits from held instrument ids, never from a strategy, a feature or the entry
  resolver. The end-of-day safety net is on the same path.
- With no open position the kill switch is enough (it blocks new orders and cancels open ones).
- It must be built and tested before paper (P6-2).
- After a feature failure a strategy's `on_fill` is silent. The risk engine and the order manager
  use the **portfolio's positions**, never anything a strategy remembers (decision 108).

## Open

- Flatten at once, or stay reduce-only until the owner says.
- A protective stop at the broker would also survive a dead process, but `OrderIntent` has no
  trigger price (decision 88) and Zerodha's stop orders are not studied here.
- A disabled strategy with a position gets the same rule (decision 105). Whether it applies per
  strategy or to the whole account is decided here.
- Loss limits, size caps and the other values of spec 5.10 are not chosen.
