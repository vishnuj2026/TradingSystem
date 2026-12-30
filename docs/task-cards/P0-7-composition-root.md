# P0-7: Composition root skeleton, fakes and command line (milestone M0)

Status: APPROVED with changes, 30 December 2026. Order: 7 of 7. Needs: all other P0 cards.

Goal: a toy loop driven by SimClock and a fake tick source runs end to end, deterministically.

Read first: CLAUDE.md, docs/decisions.md (Phase 0: 4, 5, 6, 12, 15, 17, 18, 20, 21), docs/design-spec.md sections 5.1
and 6, milestone M0 in docs/implementation-plan.md.

Files to create or change:
- src/trading/app/engine.py, src/trading/app/fakes.py, src/trading/app/cli.py
- src/trading/__main__.py
- config/example-backtest.yaml
- tests/test_engine.py, tests/golden_replay/test_determinism.py
- src/trading/core/clock.py, tests/test_clock.py (only for `SimClock.timers_fired`)
- src/trading/core/log_setup.py, tests/test_logging.py (only for the log file)

Do not change: contract files.

Requirements:
- `build_engine(config)` returns an Engine with `start()`, `stop()` and `kill()`. No Engine
  interface is added.
- Only app/ knows the profile.
- The composition root sets the fault callback and passes the bus's failure reporting and its
  `faulted` state to the clock.
- The replay driver (the fake tick source here) steps timer by timer: while `SimClock.next_due()`
  is not later than the next tick, it calls `advance_to(next_due())` and then `dispatch_pending()`.
  Guidance: periodic timers re-register for a strictly later time. One-off timers registered for
  `now()` are allowed.
- Progress detection: the driver raises `RuntimeError` if more than 1000 timers fire in the step
  loop without `now()` advancing. It counts with `SimClock.timers_fired`, a read-only count of
  callbacks run (not on the interface).
- The engine passes each clock an `on_reporter_failed` callback that logs, calls the notifier and
  stops the engine immediately, like a bus fault. A backtest ends FAILED.
- Handlers take event time from `event.ts`, never from `clock.now()`.
- The profile guards in app/profiles.py (P0-3) run before anything is built.
- `python -m trading --config <file>` runs the toy loop.
- Live and record runs also write the log to a file, `<run_id>.log`, in the run's storage folder
  (`storage_namespace`), with the same format and redaction as stderr. Phase 0 refuses both
  profiles, so this is built and tested as an option of `configure_logging` and in the engine's
  choice of path.

Details:
- Only the backtest profile with fake components works in Phase 0. Paper and record refuse with
  "not implemented". Live refuses without the confirm flag, and still refuses with it.
- Until the risk engine exists, the fault callback and `kill()` log, stop accepting events and stop
  the engine. The command line then exits non-zero.

Fault handling (decision 21):
- Every subscription made by the composition root passes `critical=` explicitly; none relies on the
  default. A handler is critical if the system cannot get flat safely, or cannot tell the owner what
  happened, without it. Critical: kill switch and risk, order manager, broker adapters, portfolio,
  journal and recorder, alert sender. Non-critical: strategies, features, entry resolver, reporting.
  Market data hub: undecided until it is built.
- The fault callback sends the human alert directly: it logs, then calls a notifier passed to the
  composition root. It does not rely on the bus. A failing notifier is logged and does not prevent
  the engine from stopping. The notifier is defined in app/ (a fake in Phase 0); no contract change.
- Backtest and paper: any critical fault ends the run as FAILED. Nothing calls `reset_fault`.
- Live: `reset_fault` is called only for an explicit operator action, never automatically.

Acceptance tests (must pass):
- A test lists every subscription the composition root makes with its `critical` value, and fails if
  one is added, removed, changed or left to the default.
- The fault callback reaches the notifier without any bus dispatch.
- A timer that keeps re-registering for `now()` makes the driver raise `RuntimeError` after 1000
  firings; a one-off timer registered for `now()` fires normally.
- A critical timer whose failure reporter raises stops the engine: the notifier is called and the
  run ends FAILED.
- A critical fault in a backtest run ends it as FAILED, and `reset_fault` is never called.
- Ticks pass from the fake source through the bus, and a timer fires at its simulated time.
- The same input gives the same event sequence twice.
- Paper, record and live refuse to start as above.
- The log file for live and record is inside the run's storage folder and contains no fake secret
  that was logged; backtest and paper get no log file.
- A failing critical handler or critical timer stops the engine; the command exits non-zero.
- Runs in CI with no network and no credentials.

Done when: pytest, ruff and mypy are clean, CI is green (M0). Human review: live guard, fault
callback and `kill()`.
