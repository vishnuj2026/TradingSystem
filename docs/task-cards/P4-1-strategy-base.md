# P4-1: Strategy base class, context and loader

Status: **approved** as built (2 January 2027; decisions 105 and 107), with the entry id change of
decision 108.
Needs: Phase 3 (built and approved, decisions 95 and 104).

Goal: a strategy is a plug-in that is loaded from config, gets bars only when its features are warm,
returns intents, and cannot stop the engine by failing.

Read first: CLAUDE.md; design spec 5.6, 5.7, 5.10 and 8; decisions 21, 24, 71, 87, 89, 103 and 104;
`core/interfaces.py` (`Context`, `Strategy`, `PortfolioView`); `core/events.py` (`OrderIntent`,
`FillEvent`); `features/engine.py` (`gate`).

Files to create or change:
- `src/trading/strategies/base.py` (the plug-in base class, the `intent_id` builder)
- `src/trading/strategies/loader.py` (discovery, parameters, startup checks)
- `src/trading/strategies/runner.py` (context, isolation, intents)
- `src/trading/app/engine.py` (wiring; the refusal of `config.strategies` goes), `app/fakes.py` (an
  empty portfolio view until P5-5)
- `src/trading/core/interfaces.py` (`Strategy.on_resume` and `Context.option_type`; **contract changes**, below)
- `tests/test_strategy_loader.py`, `tests/test_strategy_runner.py`, `tests/test_engine.py`,
  `tests/test_contracts.py`
- `docs/design-spec.md` 5.7, `docs/decisions.md`

## Requirements

### Loader

- A strategy type is a class in `trading.strategies`, registered by name. `StrategyConfig.type`
  picks it; `id` and `params` are passed to it. It builds its `needs` from its parameters.
- Refuse to start, and build nothing, on: an unknown type; a repeated id; a parameter that is
  missing, unknown or of the wrong type; a feature the registry refuses; **a `Need` with no
  features** (decision 104 item 6, so that `bars_since_gap` exists for every series); a timeframe
  the hub cannot build; a warm-up longer than the hub keeps (the last two are already refused).

### Context

- `market` (the hub, read only by convention), `portfolio` (a `PortfolioView`), `params` (read
  only), `log` (the structured logger, naming the strategy), `now()` from the injected clock.
- `option_type(instrument_id)` gives CE or PE, or None for what is not an option, and raises
  `InstrumentError` for an instrument it does not know. Ids are never parsed, so the composition
  root passes the lookup in. **Contract change** (decision 105).
- Nothing else: no broker, bus, calendar, instrument master or files.

### Delivery

- `on_bar` is called through `FeatureEngine.gate(needs, handler)`: nothing arrives until every
  declared feature is ready. It is called for each closed bar of any needed series, with the values
  delivered so far (decision 89), so a strategy checks `bar.timeframe`.
- `on_tick` is called only once the needs are ready. A bar replay has no ticks.
- `on_fill` receives the `FillEvent`s that carry the strategy's id. Nothing publishes one before
  P5-3 and P5-4; the test publishes a made one.
- `on_start` once, before the first bar; `on_stop` once, at a normal end.

### Intents

- The runner publishes each returned `OrderIntent` on the bus. **Nothing turns it into an order in
  Phase 4.**
- An intent whose `strategy_id` is not the strategy's own, or an `intent_id` already used, counts
  as a failure of the strategy.
- `intent_id` is built from the strategy id, the signal bar's end, the purpose (entry or exit),
  and the held `instrument_id` (exit) or the side with a fixed-order string of the whole spec
  (entry: underlying, kind, option type, expiry rule, strike rule), never from a random number,
  the wall clock or an object address (decisions 105 and 108). Two replays give the same intents.
  Two exits, or two entries of different specs (a straddle, a put spread), differ on one bar. Two
  identical entries on one bar share an id, so the second is refused.
- Nothing ties entry to BUY or exit to SELL: a strategy may sell to open (decision 106).

### The missing-bar rule (decisions 71 and 87; human review)

The hub drops every bar that overlaps a time the process was down, so after a restart a strategy
sees a hole.

- A strategy is sent nothing for a missing bar. Every output of every feature carries
  `bars_since_gap` (0 on the first bar after a hole).
- `on_bar`: **no entry** while `bars_since_gap` < N on the signal series. N is a strategy parameter,
  default 2, to revisit in paper trading. With N = 2 the third bar after a hole is the first that
  may enter.
- **Exits are not held back** by a hole.
- A flip inside the hole shows, if at all, on the first bar after it. A strategy holding a position
  compares `trend` with what it holds and does not wait for `flipped`.
- A feed outage while the process is up leaves the same kind of hole. The hub does not yet detect it
  (P6).

### Isolation

- An exception from any callback is caught, the strategy is disabled for the rest of the run, and
  one alert is raised (type and stack only in the log). Other strategies and the engine carry on.
- A disabled strategy gets no further callback, and its intents of that call are dropped.

### Resume (decision 24)

- `Strategy.on_resume(ctx) -> None`, default nothing. The engine calls it after a fault reset, and
  only after warm-up gating has re-opened (`close_gate`, then each series takes a bar without a
  hole). **Contract change**, approved (decision 105).
- Nothing calls `reset_fault` in v1, so only a test calls this path.

### A feature-engine failure (decision 104 item 5; human review)

- As built: all features stop, no gate lets anything through, one critical alert; a backtest ends
  FAILED. **So no strategy can exit a position after it.**
- In paper and live, **with an open position the account must go reduce-only**, with a way to
  flatten, or a protective stop, that does not depend on features. With no open position the kill
  switch is enough.
- This card builds no order handling. It keeps the engine's single `on_failure` call as the hook.
  The action is built by P5-2 and P5-3 and must exist before paper (P6-2); paper and live are not
  implemented and refuse to start until then.

## Acceptance tests (must pass)

- **A deliberately broken strategy is disabled without stopping the engine** (M4): one raises in
  `on_bar`, a second keeps getting bars, one alert, the run reaches the end of the data.
- Nothing reaches a strategy before every declared feature is ready.
- Each startup refusal above, one test each.
- After a restart in the middle of a day, the strategy sees `bars_since_gap` 0 on the first bar
  after the hole.
- `on_fill` gets only its own strategy's fills.
- Two replays publish identical intents in identical order.
- Two exits of different instruments on one bar have different `intent_id`s.
- A straddle (CE and PE, same side) and two PEs of different strikes publish both entries on one
  bar; an identical pair is refused.
- `on_resume` is called once, before the first bar after the gates re-open.
- A backtest with a disabled strategy ends FAILED.
- A failing feature: no strategy is called again, and the hook is called once.

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.

## Needs first

Nothing.

## Unverified

- How far the hub's held events are stale after a fault reset (no caller today).
- Whether N = 2 is enough (paper trading).

## Needs human review

- Missing-bar handling: no entry while `bars_since_gap` < N; exits never held.
- Restart: what a strategy sees after one; the resume step.
- A strategy disabled, or features failed, while a position is open (order handling, kill switch).
- Intent ids, which become the root of order idempotency in P5-3.

## Decided (decision 105)

1. A disabled strategy with an open position gets the same reduce-only and flatten rule as a feature
   failure; per strategy or per account is decided in P5-2.
2. A backtest with a disabled strategy runs to the end and is marked FAILED.
3. No timers in v1.
4. `Context.option_type(instrument_id)` is added.
5. The `bars_since_gap` output is enough.
