# P1-3: Canonical IDs, chain queries and lot sizes

Status: DONE, 30 December 2026 (decisions 50 and 52). For the owner's review.

Goal: the `InstrumentMaster` interface answers mapping, chain and lot-size questions as of a date.

## Blocked by

| Item | State |
|---|---|
| P1-1 | Done. |
| `from_broker` date and tick-size query | Approved (decisions 38 and 50). |

## Contract changes (approved, decision 50)

On `InstrumentMaster` in core/interfaces.py:
- `from_broker(broker: BrokerName, token_or_symbol: str, as_of: date) -> InstrumentId | None`
  (adds `as_of`, since a broker may reuse tokens after expiry, which is not verified; returns None
  when nothing matches).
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
- Expiries, strikes and lot sizes are as of the date asked. History starts at the first refresh:
  contracts that expire after it are kept, and nothing older is loaded (decision 41).
- An unknown instrument, token or date raises or returns None as the interface says. No default.

Acceptance tests (must pass, on made-up data):
- Token to canonical ID to token round-trips for an equity, the index, a future and options.
- Strikes with uneven spacing come back in order.
- `expiries` and `strikes` for a past date include contracts that have since expired.
- `lot_size` and `tick_size` differ correctly on each side of a change.
- A token used by two contracts at different times maps by `as_of`.
- Unknown token and unknown contract.
- `from_broker` with an `as_of` before history starts returns None, with no default.

Done when: pytest, ruff and mypy are clean.

## As built

- **No code may split a canonical id on whitespace.** Some ids contain spaces, for example
  `NSE:NIFTY50 PR 2X LEV`; in the dump of 31 December 2026 these were mostly indices, and a few
  equities. Some cash ids also contain a further colon, so the parts of an id must not be counted by
  splitting on `:` either. Take fields from the `InstrumentRecord`.
- `expiries` returns option expiries only (spec 5.3, chain queries), so every date it gives has
  strikes. There is no query for futures expiries; the card that needs one adds it.
- `contract` takes no date. **The resolver must check that the contract it gets is listed on the
  day**, for example with `lot_size(instrument_id, day)`, which raises if it is not.
- `SnapshotInstrumentMaster` takes an `InstrumentSnapshot`; the composition root loads it, because
  `instruments` may not import `storage`.
- A question that cannot be answered raises `InstrumentError` (core/interfaces.py, new). Its
  messages carry no data values.
- A contract is not listed after its expiry date, even if the last refresh is older than that.
- `from_broker` tries tokens first, then symbols. `from_broker` and `contract` raise rather than
  choose between two instruments.
- `to_broker` takes no date, so it gives the mapping in the latest version, also for an expired
  contract whose token the broker may since have reused. Order code must not rely on it to tell
  whether a contract still trades.
