# P1-3: Canonical IDs, chain queries, lot sizes and expired contracts

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Order: 2 of 6 (decision 39).
Needs: P1-1.

Goal: the `InstrumentMaster` interface answers mapping, chain and lot-size questions as of a date.

## Blocked by

| Item | State |
|---|---|
| P1-1 | Needed first. |
| `from_broker` date and tick-size query | Approved in principle (decision 38). Review the proposal below. |
| Audit A-1 and a lot-size source | **Partly.** The card can be built on fixtures. Loading real expired contracts and old lot sizes needs both. |

## Contract changes, for review before code

Proposed, on `InstrumentMaster` in core/interfaces.py:
- `from_broker(broker: BrokerName, token_or_symbol: str, as_of: date) -> InstrumentId`
  (adds `as_of`; a broker may reuse tokens after expiry, which is not verified).
- `tick_size(instrument_id: InstrumentId, on: date) -> Decimal` (new, like `lot_size`).

Read first: CLAUDE.md, docs/design-spec.md sections 4.3 and 5.3, src/trading/core/types.py (ID
builders), src/trading/core/interfaces.py (InstrumentMaster), docs/decisions.md (11, 30).

Files to create or change (proposed):
- src/trading/instruments/master.py, src/trading/instruments/chain.py
- tests/test_instrument_master.py

Contract files: only the two changes above, after they are approved. Update the specification
(5.3) and the tests with them.

Requirements:
- IDs are built with `cash_id`, `future_id` and `option_id`, which already exist.
- One agreed name per underlying: the spot index is `NSE:NIFTY50` while its options use `NIFTY`.
  The link between them is data, not string rules.
- Implements `InstrumentMaster`. Loaded into memory at startup.
- `strikes` returns listed strikes in ascending order. No assumed spacing.
- Expiries, strikes and lot sizes are as of the date asked, and include expired contracts for past
  dates.
- An unknown instrument, token or date raises or returns None as the interface says. No default.

Acceptance tests (must pass, on made-up data):
- Token to canonical ID to token round-trips for an equity, the index, a future and options.
- Strikes with uneven spacing come back in order.
- `expiries` and `strikes` for a past date include contracts that have since expired.
- `lot_size` and `tick_size` differ correctly on each side of a change.
- A token used by two contracts at different times maps by `as_of`.
- Unknown token and unknown contract.

Done when: pytest, ruff and mypy are clean.
