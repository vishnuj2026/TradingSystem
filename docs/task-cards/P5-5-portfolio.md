# P5-5: Portfolio and PnL

Status: **draft approved by the owner, 2 January 2027** (decision 113). Built (a91c305) and approved (decision 114).
Needs: P5-1 (the fields of a ResolvedOrder), P5-4 (fills and fees in a backtest). The position
bookkeeping itself can be built and tested first, on made-up FillEvents.

Goal: the one record of what is held and what it has made, built from fills only.

Read first: CLAUDE.md; docs/design-spec.md 5.13 and 5.14; src/trading/core/models.py (Position),
events.py (FillEvent), interfaces.py (PortfolioView, Context.option_type); decisions 23, 43, 102,
106, 108 and 112.

Files to create or change: src/trading/portfolio/positions.py, portfolio/pnl.py,
storage/sqlite.py (fills), app/engine.py, tests/test_portfolio.py, tests/test_storage.py,
tests/test_engine.py.

Do not change: contract files (types.py, events.py, models.py, interfaces.py).

Requirements:
- Positions are rebuilt from fills, never from signals or intents. Keyed by (instrument_id,
  broker, strategy_id). Quantity is signed units: positive long, negative short (decision 106).
- The same fill_id twice changes nothing.
- Realised and unrealised PnL, net of the fees on the fills. PortfolioView is read-only and scoped
  by strategy.
- A **critical** subscriber of FillEvent, ordered so that a strategy that asks after a fill sees
  the new position.
- Fills are stored with mode and run_id and reloaded after a restart in the same namespace.
  **The namespace (decision 114):** a backtest reads back its own `run_id` only, so each run
  starts with an empty portfolio; paper and live read back by mode, so a position survives
  overnight. The day's marks are scoped the same way. A backtest is restarted by giving the
  composition root its `run_id`.
- **The option_type lookup (decision 112).** Every path that runs a strategy (backtest, paper,
  live) gives the composition root a lookup that answers CE or PE for every contract it can hold.
  This includes synthesised option-history records, which are built for the import and the
  backtest only and cannot be saved in the reference database (card P5-7), so the run that builds
  them supplies them. An unknown instrument raises InstrumentError; None means not an option.
  - The lookup still answers for a held contract that has expired, and after a restart.
  - The engine's present default knows no instrument, so today a strategy is disabled as soon as
    it holds anything. A run with strategies and no lookup is refused at startup.
- Marking in a bar replay uses the last closed 1m bar (decision 80).

Decided (decision 113):
- Realised PnL by average cost.
- `day_pnl` is realised plus the change in unrealised since the day's first mark, net of fees.
- A position left over from an earlier day is possible, and is flagged.

Acceptance tests (must pass):
- Buys, partial sells, a flip through flat and a short: quantity, average price and realised PnL
  match hand-worked values, with fees.
- A repeated fill_id is ignored.
- Two strategies holding one contract are kept apart, and their total is right.
- A restart rebuilds the same positions from the stored fills.
- Two backtests on one store do not share positions; a restart within one run restores them.
- In the engine: after a fill, the strategy sees the position and can exit it; a held
  synthesised contract gives CE or PE.
- A run with strategies and no lookup is refused.

Unverified:
- How Zerodha reports positions and fills. Not needed until reconciliation (paper and live).
- The charges that make up a fee are P5-4's.

Human review: **yes** for the fill bookkeeping, restart and reload, and the keys, since risk and
the order manager size every exit from these positions. Reconciliation with the broker is not in
this card and needs its own, with human review, before live.

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.
