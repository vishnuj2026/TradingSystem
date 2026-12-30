# P1-2: Instrument dump loader for Zerodha

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Order: 4 of 6 (decision 39).
Needs: P1-1, P1-3, P1-6.

Goal: the first broker's instrument dump becomes canonical instruments and broker mappings.

## Blocked by

| Item | State |
|---|---|
| P1-1, P1-3, P1-6 | Needed first. |
| Redacted sample dump | **From the owner** (decision 37, runbook section 1). |
| Fixtures | Made-up rows in the format of the owner's sample. The sample stays in data/, never committed (decision 51). |
| Whether Zerodha serves BFO (SENSEX) | Unverified (P1-6). |
| A new runtime dependency, such as an HTTP client | Needs approval (decision 8). |

Read first: CLAUDE.md, docs/design-spec.md sections 4.3 and 5.3, the P1-6 adapter notes.

Files to create or change (proposed):
- src/trading/instruments/loaders/zerodha.py
- tests/test_loader_zerodha.py, tests/fixtures/instruments/

Do not change: contract files.

Requirements:
- Covers NFO and, if the broker serves it, BFO, plus the NIFTY 50 and SENSEX indexes and the
  equities.
- Current contracts in the dump only (decision 41).
- Output is structured fields. Canonical IDs come from the P1-3 builder, never from parsing them
  out of a broker symbol.
- Strikes, tick sizes and prices are `Decimal`, parsed from text, never through `float`.
- A row that cannot be understood is rejected and counted, never guessed. Too many rejects fail
  the load (threshold to be agreed).
- Parsing is separate from downloading, so that tests need no network.
- The download goes through `MarketDataTransport.instruments()` (P1-5), which adds the session
  and returns the bytes as sent. The loader never sees a token.
- The loader decompresses if needed and **caps the decompressed size**; over the cap, the load
  fails (owner, 30 December 2026). The transport caps only what it receives.
- Nothing is logged per row.
- **To decide before implementing** (owner, 30 December 2026): whether the store keeps the whole
  dump or only the configured underlyings and indices. The choice is then fixed from day to day:
  `save` marks everything not listed that day as gone, so changing the filter would mark the rest
  as gone.

Acceptance tests (must pass, on the made-up fixture):
- Known equity, index, future, CE and PE rows map to the expected canonical IDs.
- SENSEX rows map to BFO, if served.
- Malformed rows are rejected and counted.
- An empty or truncated dump fails the load.

Done when: pytest, ruff and mypy are clean.
