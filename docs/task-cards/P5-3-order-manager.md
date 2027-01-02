# P5-3: Order manager

Status: **DRAFT**, not complete. Written early, on 2 January 2027, to hold decision 104 item 5. The
rest is drafted before Phase 5 starts. Nothing is built.
Needs: P5-1, P5-2.

Scope: P5-3 in docs/implementation-plan.md, design spec 5.11, decisions 23, 25 and 27. All of it is
**human review**.

Selling to open must not be ruled out (decision 106): reducing exposure is judged against the
signed position, not by the order's side.

## Order tags (decision 108)

- The `intent_id` is **not** the broker's order tag. It is long and readable.
- The tag is derived from it: short, and within the length and characters the broker allows. The
  adapter notes must confirm that limit **before this is built**; it is not guessed.
- The mapping between tag and `intent_id` is kept, and survives a restart.

## A feature-engine failure with an open position (decision 104 item 5)

- While the account is reduce-only, the order manager sends only cancels and flatten orders, and
  rejects any other order that does not reduce exposure, **including orders approved or queued
  before the failure**.
- Exits never go past flat, counting working exit quantity (decision 27).
- **An exit larger than the held quantity minus the working exit quantity is clipped to it, not
  rejected** (decision 112). A strategy's exit asks for its configured lots, not the lots held,
  and is asked again on every later bar while the position stays (decision 109), so a partly
  filled position is closed by the strategy itself. Where nothing is left after the working exits,
  nothing is sent.
- Flatten orders use held instrument ids and need no feature, strategy or resolver.
- The reduce-only state must survive a restart, as the kill switch does.

## Open

- How the state is set and cleared, and by whom.
- The same state for a disabled strategy's position (decision 105); per strategy or per account
  is decided in P5-2.
- Marking an order as an exit may need a contract change (decision 27).
