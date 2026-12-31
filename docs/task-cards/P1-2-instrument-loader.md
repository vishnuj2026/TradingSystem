# P1-2: Instrument dump loader for Zerodha

Status: APPROVED with the facts below (owner, 31 December 2026; decision 55), and implemented.
Needs: P1-1, P1-3, P1-6 (all done).

Goal: the first broker's instrument dump becomes canonical instruments and broker mappings.

Read first: CLAUDE.md, docs/design-spec.md sections 4.3 and 5.3, the P1-6 adapter notes.

Files:
- src/trading/instruments/loaders/__init__.py, src/trading/instruments/loaders/zerodha.py
- config/zerodha-index-links.yaml
- tests/test_loader_zerodha.py, tests/fixtures/instruments/ (made-up rows, decision 51)

Do not change: contract files.

## The dump, as the owner's first real download showed it (31 December 2026)

- Plain UTF-8 CSV, one file per exchange (NSE, BSE, NFO, BFO), with the columns
  `instrument_token, exchange_token, tradingsymbol, name, last_price, expiry, strike, tick_size,
  lot_size, instrument_type, segment, exchange`.
- No ISIN (`isin` is None). `last_price` is ignored.
- Segments: `NSE`, `BSE`, `INDICES`, `NFO-FUT`, `NFO-OPT`, `BFO-FUT`, `BFO-OPT`.
- Indices have instrument_type `EQ`, segment `INDICES`, tick_size 0 and lot_size 0. So they are
  classified by segment, and tick_size 0 (and lot_size 0) is allowed only for them.
- Derivatives carry the underlying in `name` (NIFTY, BANKNIFTY, SENSEX). The index row is
  `NIFTY 50`, so config/zerodha-index-links.yaml links index to underlying: data, not string rules.
  An index that is not listed there keeps its tradingsymbol as canonical and underlying name.
  Linked now: NIFTY 50, NIFTY BANK, SENSEX and INDIA VIX (INDIAVIX). Others are added when a
  strategy needs them. A derivative with no index link is **not** an error.
- `instrument_token` is unique across the four files and is the key. `exchange_token` is **not**
  unique and is never used.
- `strike` can have decimals. Futures have strike 0 (stored as None).

## Requirements

- The whole dump is kept, with no filter. `save` marks everything not listed that day as gone, so a
  filter must not be introduced later without handling that.
- `tradingsymbol` is never parsed: a derivative is built from name, expiry, strike and
  instrument_type, with the P1-3 builders.
- Strikes and tick sizes are `Decimal`, parsed from text, never through `float`.
- A row that cannot be understood is rejected and counted by reason, never guessed. Rows that share
  a token or give the same canonical ID are all rejected.
- More than 0.1% rejected rows fail the load (`MAX_REJECT_FRACTION`).
- One rejected row of NIFTY, BANKNIFTY or SENSEX (`CRITICAL_UNDERLYINGS`), derivative or index
  row, fails the load. It is one whose name or tradingsymbol field is one of those names or the
  linked index's tradingsymbol, whole; a tradingsymbol is still never parsed.
- The load also fails if the linked index of NIFTY, BANKNIFTY or SENSEX (NIFTY 50, NIFTY BANK,
  SENSEX) is not in the dump. Any other missing linked index, INDIA VIX included, is a warning.
- An index record keeps lot_size 0 and tick_size 0, and `InstrumentMaster.lot_size` and
  `tick_size` raise `InstrumentError` for it.
- An empty file, a missing or extra column, a missing final newline (cut short) or an unreadable
  file fails the load. Gzip is accepted; the size after decompression is capped at 64 MiB.
- Parsing is separate from downloading. Nothing is logged per row.

## Acceptance tests (made-up rows)

- Equity, index, future, CE and PE rows map to the expected canonical IDs, SENSEX ones to BFO.
- Malformed rows are rejected and counted. An empty or truncated dump fails the load.

Done when: pytest, ruff and mypy are clean.
