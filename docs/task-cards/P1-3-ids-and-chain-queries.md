# P1-3: Canonical IDs, chain queries, lot sizes and expired contracts

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Suggested order: 2 of 7.
Needs: P1-1.

Goal: the `InstrumentMaster` interface answers mapping, chain and lot-size questions as of a date.

## Blocked by

| Open decision | Blocks this card? |
|---|---|
| First broker | No. The queries are broker-neutral. |
| Second broker | No. |
| Historical data source | No. |
| Audit of the 2021 to 2026 option data | **Partly.** The card can be built on fixtures. Loading real expired contracts and old lot sizes needs the audit and a lot-size source (exchange circulars). |

Also needed before approval, two possible contract gaps:
- `from_broker` has no date. If a broker reuses tokens after expiry (not verified), a token alone
  is ambiguous.
- Tick size is versioned (spec 5.3) but the interface has `lot_size(id, on)` and no tick size.

Read first: CLAUDE.md, docs/design-spec.md sections 4.3 and 5.3, src/trading/core/types.py (ID
builders), src/trading/core/interfaces.py (InstrumentMaster), docs/decisions.md (11, 30).

Files to create or change (proposed):
- src/trading/instruments/master.py, src/trading/instruments/chain.py
- tests/test_instrument_master.py

Do not change: contract files. For either gap above, stop and ask.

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
- `lot_size` differs correctly on each side of a change.
- Unknown token and unknown contract.

Done when: pytest, ruff and mypy are clean.
