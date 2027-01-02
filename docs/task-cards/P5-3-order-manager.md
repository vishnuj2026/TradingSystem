# P5-3: Order manager

Status: **draft approved by the owner, 2 January 2027** (decision 113). Nothing is built.
Needs: P5-1, P5-2, P5-4 (a broker), P5-5 (positions).

Goal: own each order from approval to its end, once and only once, and never take a position past
flat.

Read first: CLAUDE.md; docs/design-spec.md 5.11; interfaces.py (Broker); events.py (OrderUpdate,
FillEvent); decisions 23, 25, 27, 104, 105, 106, 108 and 112.

Files to create or change: src/trading/execution/oms.py, execution/router.py, storage/sqlite.py,
app/engine.py, tests/test_oms.py, tests/test_storage.py, tests/test_engine.py.

Do not change: contract files.

Requirements:
- States NEW, SUBMITTED, PARTIAL, FILLED, CANCELLED, REJECTED. An illegal transition is an error.
- Every transition is stored, with the intent and the resolved contract, mode and run_id, before
  the next step. A restart reloads open orders and asks the broker for its order book first.
- A retry happens only after the order book shows the first attempt did not execute. Same tag.
- A duplicate update or fill changes nothing.
- One broker in v1; the router is the place a second one goes.
- Critical subscriber.

## Order tags (decision 108)

- The `intent_id` is **not** the broker's order tag. It is long and readable.
- The tag is a hash of it: at most 20 characters, A to Z and 0 to 9 only (decision 113;
  execution/tags.py from P5-1). The same rule in backtest and live. The limit is from Zerodha staff
  replies on the Kite forum, **not the official docs** (adapter notes).
- A child order of a slice gets its tag from the `intent_id` and an index.
- The mapping between tag and `intent_id` is kept, and survives a restart.

## Exits

- Exits never go past flat, counting working exit quantity (decision 27).
- **An exit larger than the held quantity minus the working exit quantity is clipped to it, not
  rejected** (decision 112). A strategy's exit asks for its configured lots, not the lots held,
  and is asked again on every later bar while the position stays (decision 109), so a partly
  filled position is closed by the strategy itself. Where nothing is left after the working exits,
  nothing is sent.
- A clipped exit that is not a whole number of lots sends the units held (decision 113;
  **unverified** that the broker accepts it). The safety net alerts on a reject.
- Held quantity is that of the strategy, instrument and broker, from the portfolio.
- **The clip happens before the risk check** (owner, 2 January 2027): the risk engine is given the
  clipped order. It refuses an exit larger than what can be reduced, so it must never see the
  unclipped one.

## An exit that does not resolve (decision 114)

- A ResolutionReject for an exit raises a **critical** SystemAlert: a position is left unmanaged.
  The event carries only the `intent_id`, so whoever raises the alert keeps the intent to know it
  was an exit; no contract change.
- The rejection is not retried. The next bar's exit is a new intent and is resolved again
  (decision 109). The safety net (card P5-2) is the backstop.
- An entry's rejection raises no alert.

## A feature-engine failure with an open position (decision 104 item 5)

- While the account is reduce-only, the order manager sends only cancels and flatten orders, and
  rejects any other order that does not reduce exposure, **including orders approved or queued
  before the failure**.
- Flatten orders use held instrument ids and need no feature, strategy or resolver.
- The reduce-only state must survive a restart, as the kill switch does.

Acceptance tests (with the fake broker and fake clock):
- Every legal transition; each illegal one refused.
- An exit of 2 lots with 1 held sends 1; with 1 already working it sends nothing.
- A timeout with the order in the book is not sent again; without it, it is sent once.
- A restart in the middle of an order neither loses nor repeats it.
- Reduce-only rejects a queued entry and passes a flatten.
- A rejected exit alerts at critical severity and the next bar's exit is resolved; a rejected
  entry does not alert.
- The same run twice gives the same orders and tags.

Unverified: the tag limit (forum only); odd-lot exits; Zerodha's order statuses, update stream, modify and cancel behaviour.
The adapter itself is not in this card (paper and live come later).

Human review: **all of it.**

Open, for the owner:
1. How the async broker runs in a replay so that two runs are identical. Proposed: handlers queue
   requests, and the engine awaits them in order after each dispatch.
2. How the reduce-only state is set and cleared, and by whom (with P5-2).
3. Marking an order as an exit: the intent's `instrument_id` is the present mark. A field on the
   order would be a contract change (decision 27).

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.
