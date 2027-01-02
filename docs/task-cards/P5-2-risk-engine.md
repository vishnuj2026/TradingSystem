# P5-2: Risk engine and kill switch

Status: **risk engine and kill switch built as a draft, waiting for review** (card approved as a
draft, decision 113). The safety net and flatten path are not built: they come with P5-3.
Needs: P5-1 (ResolvedOrder), P5-5 (positions and day PnL), P5-4 (a broker to test against). The
safety net and the flatten path send through P5-3; they are built with it.

Goal: the last gate before an order leaves, and a way to get flat that depends on nothing that can
have failed.

Read first: CLAUDE.md; docs/design-spec.md 4.5, 5.10 and 9; interfaces.py (RiskEngine, Clock);
models.py (Approved, Rejected); decisions 23, 25, 27, 104, 105, 106, 108 and 112.

Files to create or change: src/trading/execution/risk.py, execution/killswitch.py,
execution/squareoff.py, storage/sqlite.py, core/config.py, app/engine.py, tests/test_risk.py,
tests/test_killswitch.py, tests/test_squareoff.py, tests/test_storage.py,
config/example-backtest.yaml.

Do not change: contract files.

Requirements:
- `check(order)` returns Approved (with child orders when sliced) or Rejected with the check's
  name; a rejection publishes RiskReject and is logged.
- Checks of spec 5.10: order size and freeze slicing; per-strategy and global position limits;
  daily loss limits; margin; quote sanity (in a bar replay, the age of the last closed 1m bar);
  order rate; duplicate intent_id, kept across a restart; trading window; mode guards, which the
  composition root supplies as settings.
- Limits come from config. A limit that is not set is a refusal to start in paper and live.
- **Kill switch:** operator, max loss, or a feed or broker fault. Blocks new orders, cancels open
  ones, optionally flattens. Survives a restart until the operator clears it.
- **Reduce-only:** while faulted or killed, only cancels and orders that reduce exposure pass,
  including ones queued before the fault. Reducing is judged against the signed position, not the
  side; selling to open is not ruled out (decision 106).
- **Feature-engine failure with a position** (decision 104.5): in paper and live the account goes
  reduce-only, working entries are cancelled, and there is a way to flatten that uses held ids and
  no strategy, feature or resolver. A disabled strategy's position gets the same rule
  (decision 105). Built and tested before paper (P6-2).
- A strategy's `on_fill` is silent after a feature failure: use the portfolio's positions, never
  anything a strategy remembers (decision 108).
- **Safety net:** a critical timer (config, proposed 15:20) builds exits from held ids: held minus
  working exit quantity. Stale working exits are cancelled first; an unconfirmed cancel still
  counts as working and alerts the owner (decision 27).
- Critical subscribers. A failure in a check rejects the order; it never passes it.
- **An exit that does not resolve** (decision 114): a ResolutionReject for an exit leaves a
  position unmanaged and raises a critical alert (card P5-3 wires it). The next bar's exit is
  resolved again. The safety net is the backstop: it builds exits from held ids and does not
  depend on the resolver.

Decided for v1, long only (decision 113):
- A feature-engine failure with a position: flatten at once, for the whole account.
- A disabled strategy: its own positions are flattened at once.

Acceptance tests (with the fake clock and fake broker):
- Each check passes just inside its limit and rejects just outside.
- Killed: an entry is rejected, a reducing order passes, and a restart is still killed.
- A queued entry approved before a fault is rejected at send.
- The safety net with a partly filled exit sends only the rest; with an unconfirmed cancel it
  waits and alerts; with the strategy disabled and the features failed it still flattens.
- A short position is reduced by a buy.
- With every exit rejected by the resolver, the safety net still flattens.

Unverified: freeze quantities; order rate limits; how margin is computed; the broker's
auto-square-off time; Zerodha stop orders. None is guessed; each is a config value or left out.

Human review: **all of it.**

Answered by the owner, 2 January 2027 (decision 116):
1. A feed or broker fault blocks new entries at once with a critical alert, and does not flatten;
   the safety net does, at its time. Built for the broker: a session that is expired, failed or
   needs the operator. There is no live feed yet; P6-1 calls `connection_fault`.
3. A backtest or paper run uses loose placeholder values, labelled as such
   (config/example-backtest.yaml). The live values are the owner's to set later.
4. The operator clears the kill switch with `tools/clear_kill_switch.py --db PATH --mode MODE
   --by NAME --reason TEXT` (and `--run-id` for a backtest), with the run stopped. It prints the
   record, asks for a typed confirmation, and keeps who, why and what was cleared (table
   `kill_clear`; schema 106). Triggering it by hand in a running engine is `Engine.kill`; no
   command reaches a running process yet.

Open, for the owner:
2. A protective stop at the broker would survive a dead process, but `OrderIntent` has no trigger
   price (decision 88) and stop orders are not studied.
5. Slicing is named in spec 5.10 (risk) and in plan P5-3 (order manager). Proposed: risk slices,
   because `Approved.orders` carries the children; the order manager only sends them.

## Built so far, and the choices made (for review)

- `execution/risk.py`, `execution/killswitch.py`, the `risk` config section, and two tables in the
  fill database (`kill_switch`, `intent`; schema 104, so a database of 103 is refused).
- An order "reduces" if it is opposite to its strategy's signed position and no larger than that
  less the exits working. A reducing order is refused only as a duplicate, by the mode guard, or
  when it does not in fact reduce. It is never held back by the window, quote age, size, position,
  loss, margin or rate checks. An order by instrument_id that does not reduce is refused.
- A limit is inclusive, except a daily loss, which refuses when reached.
- Margin is checked for a buy only (value at the limit or last close). Where margin is checked an
  opening sell is refused, because its margin is not computed.
- `check_send` repeats the kill switch, fault, disabled-strategy, window and reducing checks.
- `working` (the order manager's unfinished orders) is empty until P5-3.
- In the engine: the loss watch, the kill switch, reduce-only after a feature failure and blocking
  a disabled strategy. Nothing calls `check` yet, and a kill still stops the run.

**The daily-loss watch** (owner, 2 January 2027) runs on each fill, and on a bar of a held contract
at most once a minute of event time. It does not run on ticks. A loss can therefore be seen up to
about a minute late; each check of an entry looks at the loss again. A synthetic test (1,000
holdings, 1,000,000 bar events) asks the portfolio 1,000 times and took 3.2 s on the development
machine.

**`daily_loss_action`** (owner, 2 January 2027) is required whenever a daily loss limit is set:
- `lockout_day`: no more entries for the rest of the day, exits allowed, one critical alert, cleared
  at the next session. The account's limit blocks every strategy, a strategy's limit that strategy.
  It is kept across a restart (table `lockout`; schema 105, so a database of 104 is refused).
- `kill_switch`: as built. The account's limit triggers the kill switch; a strategy's limit blocks
  its entries while the loss is over it.

The backtest config uses `lockout_day`.

Left for P5-3: squareoff.py and its tests, calling `check` and `check_send`, cancelling and
flattening on a kill, keeping the run going after a kill.

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.
