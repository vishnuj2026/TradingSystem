# CLAUDE.md: Automated Trading System (core engine)

Read this file first in every session. Copy it to AGENTS.md if you use a tool that expects that name.

## What this project is

A modular automated trading system for Indian markets. One event-driven engine runs in four profiles:
backtest, paper, live and record. Strategy, feature, risk and order logic are identical in every
profile. Only three things change: the data source, the broker adapter and the clock.

Reference documents (the specification wins over this file if they conflict):
- docs/design-spec.md: module functions, interfaces, dependencies.
- docs/implementation-plan.md: phases, task IDs (P0-1, P1-2, ...) and milestones.
- docs/decisions.md: decisions made outside the two documents above, and open questions.
- docs/task-cards/: one card per task, with files to touch and acceptance tests.
Read only the sections relevant to your task, not whole files. See docs/README.md for an index.

## Commands

The project uses a virtual environment at `.venv` (Python 3.12, Windows). Always call the venv's
Python directly, so no activation is needed and the right interpreter is used in every session.
Never use the system `python` or `pip`, and never change Python versions.

```
.venv\Scripts\python.exe -m pip install -e ".[dev]"   # install
.venv\Scripts\python.exe -m pytest                    # tests (must pass before a task is done)
.venv\Scripts\python.exe -m ruff check src tests
.venv\Scripts\python.exe -m mypy src                  # strict mode, must be clean
```

If `.venv` does not exist, create it once with `py -3.12 -m venv .venv`.

## Repository layout

```
src/trading/
  app/         engine (composition root), profile guards, command-line entry point
  core/        types, events, models, interfaces, bus, clock, calendar, config
  instruments/ master, chain, per-broker loaders
  feeds/       base, per-broker adapters, failover, replay
  hub/         hub, bar_builder, journal, subscription_planner
  features/    registry, engine, library/ (sma, ema, atr, supertrend)
  strategies/  base, supertrend/
  execution/   resolver, risk, oms, router, brokers/ (base, per-broker, simulated)
  sessions/    session manager, per-broker login
  portfolio/   positions, pnl, reconcile
  storage/     parquet, sqlite, journal files
  reporting/   metrics, reports, alerts
  tools/       import_history, run_backtest, compact_eod, run_recorder
config/        configuration files; calendars/ holds calendar and expiry data
tests/         unit, integration, golden_replay
```

## The contracts (do not break them)

`src/trading/core/types.py`, `events.py`, `models.py` and `interfaces.py` are the contracts between
modules. Code against them.
- Do not change a signature, field or enum there without saying so in your summary, updating the
  specification and updating every affected test.
- Do not add a new cross-module dependency without checking the dependency rules below.
- If a task seems to need a contract change, stop and ask.

## Dependency rules

Dependencies point one way: strategy, then feature engine, then hub, then feed. Never the reverse.

| Module | May import from |
|---|---|
| app (composition root) | all modules except tools |
| `__main__.py` | app |
| tools | all modules |
| core | nothing in the project |
| sessions | core, storage |
| instruments, storage | core |
| feeds | core, instruments |
| hub | core, instruments, storage |
| features | core |
| strategies | core, features |
| execution (resolver, risk, oms, brokers) | core, instruments, storage |
| portfolio | core, storage |
| reporting | core, storage, portfolio |

- Feeds, hub data and portfolio data are reached through the interfaces in `core/interfaces.py`
  (`FeedAdapter`, `MarketDataView`, `PortfolioView`), passed in by the composition root.
- `sessions` reports problems by publishing `SystemAlert` and `SessionStatusChanged` on the bus.
  It never imports `reporting`.
- The hub never imports strategies, risk, the order manager or the portfolio.
- Only `__main__.py` and `tools/` may import `app`. Nothing imports `tools`. `tools/` follows the
  same lint rules as everything else (no mode checks, no `datetime.now()`).
- Feeds, instrument loaders and brokers use the `SessionManager` interface from core, never the
  `sessions` package.
- The feature library is pure functions and small classes: no I/O, no hub access.
- Only the composition root (`app/engine.py`) knows which profile is running. No other module may
  check the mode. There is no `if mode == "live"` anywhere else.

## Coding conventions

- Python 3.11 or later, full type hints, `mypy --strict` clean, ruff clean, line length 100.
- Events and models are frozen dataclasses. Never mutate; create a new one.
- Prices and money are `Decimal`. Never `float`. Strikes are `Decimal` and formatted with
  `format_strike`.
- All datetimes are timezone-aware. Exchange timezone is Asia/Kolkata. Storage uses UTC.
- Never call `datetime.now()` or `time.time()`. Ask the injected `Clock`.
- Inside the core, instruments are `InstrumentId` only. Broker symbols and tokens live only in
  broker adapters and the instrument master.
- Strategy callbacks are synchronous and fast. Feeds and brokers are async.
- Resolve a contract once. Retries, modifies and cancels reuse the `ResolvedOrder`. Exits use the held
  `instrument_id`, never a symbolic spec.
- Use bounded data structures in anything that runs all day. No unbounded lists or dicts of ticks.
- Log with the structured logger. Never log secrets, tokens or full request headers.
- Never log per tick or per bar, at any level. Log events only: things that happen occasionally,
  such as orders, fills, state changes and faults.
- A logged exception shows its type and stack only. Inherit `SafeMessageError` (core/errors.py)
  only if the message can never contain a data value or a secret.

## Testing rules

- Every task ships with tests. A task is not done until `pytest`, `ruff` and `mypy` all pass.
- Use fakes (fake clock, fake feed, fake broker) and recorded fixtures. Tests never need the network.
- Features: incremental result must equal the vectorised result, and match a reference value.
- Pipeline changes need a golden replay test: the same recorded day gives identical bars, features,
  intents and fills on every run.
- Bug fixes start with a failing test that reproduces the bug.

## Safety rules (strict)

- Never run live mode. Never place a real order. Never use live credentials. Work against fakes,
  fixtures, replay data and the simulated broker only.
- Never commit secrets, tokens, API keys or account numbers, including in fixtures and test data.
  Redact saved broker responses before storing them as fixtures.
- Backtest builds load no credentials. Record and paper builds load `DATA_` credentials only, and
  treat them as able to place orders; the profile guard refuses any `TRADING_` secret in them.
- Backtest, paper and record builds never import or load a real broker order adapter. Paper orders
  go only to the simulator.
- The market-data path cannot place orders: by its code, and by the endpoint allow-list of the one
  module there that may use a network library.
- Anything touching order placement, the order state machine, risk limits, the kill switch or
  reconciliation needs human review. Say so clearly in your summary.
- Do not guess broker API behaviour. Use the adapter notes and recorded sample responses. If they
  are missing, stop and ask.

## How to work on a task

1. Read the task card, the relevant specification section and the contract files.
2. Touch only the files the task card lists. If more files need to change, explain why first.
3. Write the tests, then the implementation. Keep changes small and focused.
4. Run `pytest`, `ruff` and `mypy`. Fix everything.
5. Summarise: what changed, which tests were added, any contract or spec impact, anything that
   needs human review, and anything you were unsure about.

## Git

- Never use `git add -A` or `git add .` in this repository. Add explicit file paths only.
- Check `git status` before each commit.

## When to stop and ask

- The specification and the task card disagree, or the task is ambiguous.
- A contract change seems necessary.
- You need broker behaviour that is not documented in the adapter notes or fixtures.
- A change would affect risk checks, order handling or credentials.
- You are tempted to work around a failing test instead of fixing the cause.

## Out of scope for v1

Greeks and IV analytics, the strategy selector, multi-leg baskets, low-latency execution and a full
web UI. Interfaces for them exist (`GreeksProvider`) so they can be added later. Do not build them
unless a task card says so.
