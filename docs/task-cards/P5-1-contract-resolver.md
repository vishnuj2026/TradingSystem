# P5-1: Contract resolver

Status: **DRAFT**, for the owner. Nothing is built.
Needs: Phase 4 (done), D-1 (approved). P5-7 for a run on real option data, not for the code.

Goal: turn one intent into one canonical contract, once.

Read first: CLAUDE.md; docs/design-spec.md 5.9 and 8; src/trading/core/types.py (InstrumentSpec),
events.py (ResolvedOrder, ResolutionReject), interfaces.py (ContractResolver, InstrumentMaster,
QuoteSource); instruments/chain.py; decisions 43, 52, 80, 88, 104, 105 and 108; card D-1.

Files to create or change: src/trading/execution/resolver.py, core/config.py, app/engine.py,
tests/test_resolver.py, tests/test_config.py, tests/test_engine.py, config/example-backtest.yaml.

Do not change: contract files (see Open: two points may need it).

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

Acceptance tests (made-up instruments and bars):
- Each expiry rule, including a holiday week, expiry day before and after the close, and the
  days-to-expiry value.
- ATM and offsets over an uneven strike list; a tie; a step off the end is rejected.
- A stale spot, no spot, an unlisted strike and an unknown underlying are rejected.
- A bar replay never picks a strike whose first bar closes after t.
- An exit keeps the held id and needs no spot.

Unverified: the broker's order tag limit (see Open). Nothing else about the broker is needed.

Human review: lot size and quantity, and how an exit becomes an order.

Open, for the owner:
1. **Spot instrument.** A spec names the underlying `NIFTY`; the spot is `NSE:NIFTY50`, and no
   InstrumentMaster method links them. Proposed: a config map in the run config. The other way
   is a contract change.
2. **Candidates in a bar replay** must come from stored bars, not from the instrument records, or
   the choice looks ahead. Proposed: a small provider that the composition root passes in (live:
   listed strikes; backtest: strikes with a closed bar). If it belongs in core/interfaces.py, that
   is a contract change.
3. **Tie** between two strikes at one distance from spot (card D-1 leaves it here). Proposed: the
   lower strike.
4. **Who turns an exit intent into a ResolvedOrder.** Proposed: this module, as a pass-through
   with the held id and lot size, no spot and no rules.
5. **client_tag.** ResolvedOrder requires one, and the broker's limit is not in the adapter notes
   (decision 108). The same choice as in P5-3.
6. The stale-spot threshold and the days-to-expiry value (calendar or trading days) are not chosen.

Done when: pytest, ruff and mypy are clean, and the summary lists anything needing human review.
