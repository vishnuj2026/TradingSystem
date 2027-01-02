# P5-1: Contract resolver

Status: **draft approved by the owner, 2 January 2027** (decision 113). Built (532766f) and approved (decision 114).
Needs: Phase 4 (done), D-1 (approved). P5-7 for a run on real option data, not for the code.

Goal: turn one intent into one canonical contract, once.

Read first: CLAUDE.md; docs/design-spec.md 5.9 and 8; src/trading/core/types.py (InstrumentSpec),
events.py (ResolvedOrder, ResolutionReject), interfaces.py (ContractResolver, InstrumentMaster,
QuoteSource); instruments/chain.py; decisions 43, 52, 80, 88, 104, 105 and 108; card D-1.

Files to create or change: src/trading/execution/resolver.py, execution/tags.py, core/config.py,
app/engine.py, tests/test_resolver.py, tests/test_tags.py, tests/test_config.py,
tests/test_engine.py, config/example-backtest.yaml.

Do not change: contract files.

Requirements:
- AbsoluteStrike, AtmOffset and PremiumTarget. DeltaTarget is refused at startup.
- Expiry from the calendar rule. Config value: below that many days to expiry, use the next expiry
  (decision 105).
- Spot from the hub, rejected if older than a config threshold. In a bar replay it is the close of
  the last closed 1m bar (decision 80).
- ATM is the nearest listed strike; AtmOffset(n) steps through the real list, never a spacing.
- In a bar replay the candidates are the strikes with a bar closed by t that day, ATM no farther
  than 100 points from spot, and PremiumTarget is refused (card D-1). The resolver is **given** the
  candidate list; it never checks the run mode.
- PremiumTarget: the mid only, rejected outside the tolerance, and a strike with no fresh quote is
  skipped.
- Lot size as of the day, or the fixed policy of the run (decision 43). An underlying missing from
  the policy is a refusal at startup, never a mix.
- Quantity = lots × lot size. The ResolvedOrder carries the intent, the spot and the matched value.
- Intents with an instrument_id are not resolved. They keep that id.
- A rejection is a ResolutionReject with a reason. A non-critical subscriber (the entry resolver).
  The flatten path never calls it.

Decided (decision 113):
- The spot of an underlying is the instrument that the config map `spot_instruments` names
  (`NIFTY: NSE:NIFTY50`). A strategy's underlying with no entry is refused at startup.
- The candidates come from a provider passed to the resolver's constructor and defined in
  execution/resolver.py.
- A tie between two strikes goes to the lower one.
- Days to expiry are calendar days. The example config has 0; the second case is 1 (on expiry day,
  the next expiry).
- The spot age limit is 120 seconds in the example config, for a bar replay.
- An exit is a pass-through: the held id and its lot size, no spot and no rules.
- `client_tag`: at most 20 characters, A to Z and 0 to 9, a hash of the intent_id (execution/tags.py,
  with the tag of a child order from the intent_id and an index).

Acceptance tests (made-up instruments and bars):
- Each expiry rule, including a holiday week, expiry day before and after the close, and the
  days-to-expiry value.
- ATM and offsets over an uneven strike list; a tie; a step off the end is rejected.
- A stale spot, no spot, an unlisted strike and an unknown underlying are rejected.
- A bar replay never picks a strike whose first bar closes after t.
- An exit keeps the held id and needs no spot.

Unverified: the order tag limit comes from the Kite forum, not the docs (adapter notes).

Human review: lot size and quantity, and how an exit becomes an order.

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.
