# P1-7: Cross-broker instrument matching

Status: DRAFT, 30 December 2026. Not approved. Do not implement. **Deferred until a second broker is chosen** (decision 33).
Needs: P1-2, P1-3.

Goal: two brokers' entries for one instrument get one canonical ID.

## Blocked by

| Item | State |
|---|---|
| Second broker | **Deferred** (decision 33). |
| Saved dump from the second broker, and its terms on storing it | From the owner, after the broker is chosen. |

Read first: CLAUDE.md, docs/design-spec.md section 5.3, docs/decisions.md (11).

Files to create or change (proposed):
- src/trading/instruments/loaders/<second broker>.py (parsing only; no session or download)
- src/trading/instruments/match.py
- tests/test_matching.py, tests/fixtures/instruments/

Do not change: contract files.

Requirements:
- Equities are matched on ISIN, derivatives on underlying, expiry, strike and type. ISIN is not in
  `BrokerInstrument`; if it must be stored, say so and ask before changing a contract.
- Never matched on broker symbol strings.
- Differences in lot size or tick size are flagged, not silently resolved.
- Unmatched instruments are reported as counts and a list.

Acceptance tests (must pass, on the two fixtures):
- The same equity, index and option from both dumps give one ID with two mappings.
- A lot-size disagreement is flagged.
- An instrument listed by only one broker is reported.

Done when: pytest, ruff and mypy are clean.
