# P0-7: Composition root skeleton, fakes and command line (milestone M0)

Status: APPROVED with changes, 30 December 2026. Order: 7 of 7. Needs: all other P0 cards.

Goal: a toy loop driven by SimClock and a fake tick source runs end to end, deterministically.

Read first: CLAUDE.md, docs/decisions.md (Phase 0: 4, 5, 6, 12, 15, 17, 18), docs/design-spec.md sections 5.1
and 6, milestone M0 in docs/implementation-plan.md.

Files to create or change:
- src/trading/app/engine.py, src/trading/app/fakes.py, src/trading/app/cli.py
- src/trading/__main__.py
- config/example-backtest.yaml
- tests/test_engine.py, tests/golden_replay/test_determinism.py

Do not change: contract files.

Requirements:
- `build_engine(config)` returns an Engine with `start()`, `stop()` and `kill()`. No Engine
  interface is added.
- Only app/ knows the profile.
- The composition root sets the fault callback and passes the bus's failure reporting to the
  clock.
- The profile guards in app/profiles.py (P0-3) run before anything is built.
- `python -m trading --config <file>` runs the toy loop.

Details:
- Only the backtest profile with fake components works in Phase 0. Paper and record refuse with
  "not implemented". Live refuses without the confirm flag, and still refuses with it.
- Until the risk engine exists, the fault callback and `kill()` log, stop accepting events and stop
  the engine. The command line then exits non-zero.

Acceptance tests (must pass):
- Ticks pass from the fake source through the bus, and a timer fires at its simulated time.
- The same input gives the same event sequence twice.
- Paper, record and live refuse to start as above.
- A failing critical handler or critical timer stops the engine; the command exits non-zero.
- Runs in CI with no network and no credentials.

Done when: pytest, ruff and mypy are clean, CI is green (M0). Human review: live guard, fault
callback and `kill()`.
