# P7-2: Reconciliation, and what live order handling needs

Status: **DRAFT**, not approved and not complete. Written early, on 2 January 2027, to hold the
requirements of decision 117. The rest is drafted before it starts.
Needs: P5-3; a real order adapter (P7-1); adapter notes on the order book and positions.

Scope: see P7-2 in docs/implementation-plan.md (reconciliation of positions and orders, with
mismatch handling) and design spec 5.11, 5.12 and 9. A position mismatch alerts and blocks new
orders for the instrument until it is resolved.

Nothing here is needed against the simulated broker. **All of it is needed before paper or live
is trusted with it**, and (a), (b), (c) and (g) before a real order adapter is wired.

## Requirements (decision 117)

### (a) Never send again blindly

A send that fails is sent again **only** after an error that proves the order never reached the
broker. After a timeout or an unknown result: wait, read the order book, reconcile. A flatten sent
twice in error opens a short. Do not assume that a repeated tag stops a duplicate at the broker.

Today (`execution/oms.py`, `_send`): after any exception the order book is read once, and an order
that is not in it is sent a second time. That is wrong for a real broker, whose book may not show
the order yet.

### (b) An illegal change of order state

In live and paper (for example CANCELLED then FILLED): a critical alert, the stored state is kept,
a reconcile is started, and the run does **not** stop. A backtest still raises.

Today every profile raises. Only the composition root may choose between the two: the order
manager does not check the mode.

### (c) Positions with no strategy

Positions with no `strategy_id` are flattened by a kill and by the safety net. Reconciliation
attributes them to a strategy or flags them.

### (g) Cancel at the order's broker

A cancel goes to the broker of the order (the router's `broker_for`). Today `_cancel_now` uses the
single broker. Due before a second broker exists.

## Acceptance tests (fake broker and fake clock)

- A send that times out, with an order book that does not show the order yet: one order is placed,
  not two, and it counts as working until reconciled.
- A send that fails with an error proving it never arrived: it is sent again.
- A flatten whose result is unknown never becomes two flattens.
- CANCELLED then FILLED in paper: one critical alert, the state is kept, a reconcile starts, and
  the run goes on. In a backtest it raises.
- A position with no `strategy_id` is closed by a kill and by the safety net, and is flagged.
- With two brokers, a cancel reaches the one that holds the order.

## Blocked by

| Item | State |
|---|---|
| Which errors of Zerodha's place-order call prove the order never arrived | **Unverified**; not to be guessed. |
| How soon an order shows in Zerodha's order book | **Unverified**. |
| How long to wait before reconciling an unknown result | Not chosen. |
| A position with no `strategy_id` in the book and the events | Check the contracts first; a change stops for the owner. |

**Needs human review:** all of it.
