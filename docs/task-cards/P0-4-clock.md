# P0-4: RealClock and SimClock with timers

Status: APPROVED with changes, 30 December 2026. Order: 3 of 7. Needs: P0-2.

Goal: one source of time, with cancellable timers that fire deterministically.

Read first: CLAUDE.md, docs/decisions.md (Phase 0: 6, 17), docs/design-spec.md section 5.2,
src/trading/core/interfaces.py (Clock).

Files to create or change:
- src/trading/core/clock.py
- src/trading/core/interfaces.py (approved: `TimerHandle`, returned by `call_at`, and the
  `critical` argument)
- docs/design-spec.md (5.2)
- tests/test_clock.py, tests/test_contracts.py

Do not change: types.py, events.py, models.py.

Requirements:
- `call_at(ts, fn, *, critical: bool = False) -> TimerHandle`; `TimerHandle.cancel()`.
- Same-timestamp timers fire in registration order.
- A timer in the past fires on the next dispatch, never inside `call_at`.
- `SimClock.advance_to(ts)` fires due timers in time order and never goes backwards. Only the
  replay feed calls it (the fake tick source in P0-7 plays that role).
- A failing critical timer (square-off, risk) publishes `SystemAlert(CRITICAL)` and calls the same
  fault callback as the bus.
- A failing timer of either kind is logged and does not stop later timers.

Details:
- Both clocks take the bus's `report_critical_failure` as a required constructor argument.
- Both clocks take a required `faulted: Callable[[], bool]`. While it returns True, non-critical
  timers are dropped with a CRITICAL log and critical timers still fire (decision 22).
- Critical timers must be named functions, not lambdas: alerts are counted by callback name, so two
  lambdas in one function would share one alert.
- A timer that raises past the clock's own handling does not lose the other due timers. A failing
  reporter is logged and the clock carries on. It then sets the read-only `reporter_failed` property
  and drops non-critical timers from then on.
- Both clocks take a required `on_reporter_failed: Callable[[], None]`, called once on the first
  reporter failure. If it raises, that is logged and the clock carries on (decision 26).
- `SimClock.next_due()` (not on the interface) returns when the next timer will fire, never before
  `now()`, or None.
- The alert takes the timer's due time. One alert per callback name until reset, as for bus
  handlers (decision 18), so a square-off that re-schedules itself cannot flood alerts.
- "Next dispatch" for SimClock means the next `advance_to`, including `advance_to(now())`. A timer
  registered by a callback for a later time within the target fires in the same call; one at or
  before `now()` waits for the next call, so a callback cannot loop for ever.
- During a callback, `now()` is the timer's due time (unchanged for a past timer).
- `advance_to` an earlier time raises `ValueError`. Naive datetimes are rejected.
- Cancelling twice, or after firing, does nothing.
- RealClock takes the asyncio loop as an argument and returns Asia/Kolkata times. It is the only
  code allowed to read system time.

Acceptance tests (must pass):
- Ordering by time, then by registration.
- Cancelled timers do not fire, including one cancelled by an earlier callback at the same time.
- Past timers, backwards advance and naive datetimes behave as above.
- A failing critical timer raises one CRITICAL alert and calls the fault callback, on both clocks.
- A failing non-critical timer is logged only, and later timers still fire.
- RealClock fires and cancels on a real loop with very short delays, with no network.

Done when: pytest, ruff and mypy are clean. Human review: critical timer fault handling.
