# P1-2: Instrument dump loader for the first broker

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Suggested order: 4 of 7.
Needs: P1-1, P1-3, P1-6.

Goal: the first broker's instrument dump becomes canonical instruments and broker mappings.

## Blocked by

| Open decision | Blocks this card? |
|---|---|
| First broker | **Yes.** The dump format, symbols and segments are the broker's. |
| Second broker | No. |
| Historical data source | No. |
| Audit of the 2021 to 2026 option data | No. Mapping the old data's symbols is importer work (P2-6). |

Also needed before approval:
- A saved dump from the first broker, **supplied by the owner** (agents do not use live
  credentials), checked for account data before it becomes a fixture.
- Whether the broker serves BFO (SENSEX).
- Whether the broker's terms allow storing the dump, or an extract of it, in the repository.
- Any new runtime dependency (for example an HTTP client) needs approval (decision 8).

Read first: CLAUDE.md, docs/design-spec.md sections 4.3 and 5.3, the P1-6 adapter notes.

Files to create or change (proposed):
- src/trading/instruments/loaders/<broker>.py
- tests/test_loader_<broker>.py, tests/fixtures/instruments/

Do not change: contract files.

Requirements:
- Covers NFO and, if the broker serves it, BFO, plus the NIFTY 50 and SENSEX indexes and the
  equities.
- Output is structured fields. Canonical IDs come from the P1-3 builder, never from parsing them
  out of a broker symbol.
- Strikes, tick sizes and prices are `Decimal`, parsed from text, never through `float`.
- A row that cannot be understood is rejected and counted, never guessed. Too many rejects fail
  the load (threshold to be agreed).
- Parsing is separate from downloading, so that tests need no network.
- The download takes its session from the `SessionManager` interface, if the broker requires one.
- Nothing is logged per row.

Acceptance tests (must pass, on the saved fixture):
- Known equity, index, future, CE and PE rows map to the expected canonical IDs.
- SENSEX rows map to BFO, if served.
- Malformed rows are rejected and counted.
- An empty or truncated dump fails the load.

Done when: pytest, ruff and mypy are clean.
