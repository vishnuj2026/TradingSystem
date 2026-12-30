# P0-2: In-process event bus

Status: APPROVED with changes, 30 December 2026. Order: 2 of 7. Needs: P0-1.

Goal: one deterministic FIFO event bus with isolated handler failures.

Read first: CLAUDE.md, docs/decisions.md (Phase 0: 5, 17, 18, 20), docs/design-spec.md sections 4.1,
4.5 and 9, src/trading/core/interfaces.py (EventBus). The event types already exist in events.py.

Files to create or change:
- src/trading/core/bus.py
- src/trading/core/interfaces.py (approved change to `EventBus.subscribe`)
- docs/design-spec.md (4.5: replaces "one queue per subscriber")
- tests/test_bus.py, tests/test_contracts.py

Do not change: types.py, events.py, models.py.

Requirements:
- `subscribe(event_type, handler, *, critical: bool = False)`.
- One global FIFO queue and one dispatch loop. Handlers are synchronous.
- An event published inside a handler is delivered after the current event finishes.
- Subscribing to a type also receives its subclasses.
- A failing non-critical handler is logged; other handlers still run.
- A failing critical handler publishes `SystemAlert(CRITICAL)` and calls the fault callback.
- One alert per handler: later failures of the same handler raise no new alert until the fault
  callback's owner resets it. They are still logged at CRITICAL and still call the callback.
- Disabling a failed strategy belongs to the strategy wrapper (P4-1), not the bus.

Details:
- `publish()` only queues. The concrete class has `dispatch_pending()`, which the engine calls.
  A nested call does nothing.
- Handlers for one event run in subscription order, including across base and subclass
  subscriptions.
- The fault callback is a required constructor argument, so it cannot be forgotten.
- The concrete class has `report_critical_failure(...)`, which does the log, alert and callback
  steps. The clock uses it too (P0-4), so both behave the same.
- The concrete class has `reset_fault(...)` to allow a new alert. The bus never resets by itself.
- After a critical failure, the other critical handlers for that event still run.
- Faulted state (decision 20): after a critical failure, or a fault callback that raises, only
  critical subscribers receive events. Deliveries to non-critical subscribers are held in order,
  including events already queued. A full queue counts as a critical failure.
- `reset_fault(source)` clears one source; the bus resumes only when no faulted source is left.
  `faulted` and `faulted_sources` report the state.
- The held backlog is bounded by the maximum depth. Events queued at the time of the fault are kept;
  if the backlog fills, newer ones are not delivered to non-critical subscribers (logged CRITICAL).
- If a critical handler fails while handling the bus's own alert, log CRITICAL and call the
  callback, but publish no further alert.
- The alert takes the failed event's `ts`.
- The queue has a configurable maximum depth. Exceeding it is a fault; events are never dropped
  silently.

Acceptance tests (must pass):
- FIFO order across event types; nested publish is delivered afterwards, never re-entrantly.
- A base-class subscriber receives subclass events.
- Non-critical failure: logged, others run, no fault callback.
- Critical failure: one CRITICAL alert, callback called, dispatch continues.
- A critical handler failing on many events raises one alert, while every failure is logged and
  calls the callback. After a reset, the next failure raises one more.
- Two failing critical handlers raise one alert each.
- A critical handler that fails on the bus's own alert does not loop.
- A fault callback that raises is logged and does not stop dispatch.
- Exceeding the maximum depth is reported as a fault.
- Two identical runs deliver an identical sequence.
- After a critical failure, a non-critical handler gets nothing, including events already queued;
  critical handlers still get events.
- A raising fault callback leaves the bus faulted. `reset_fault` resumes delivery.
- A non-critical failure alone does not change delivery.

Done when: pytest, ruff and mypy are clean. Human review: fault handling (it will drive the kill
switch).
