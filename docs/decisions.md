# Decisions and open questions

Decisions made outside the design specification and implementation plan. Dates are 2026.
If a decision changes, edit this file and say why.

## Scope

- Recorded and tested instruments: NIFTY 50 (NSE, segment NFO) and SENSEX (BSE, segment BFO).
- Reference strategy: Supertrend(10,3) on 5-minute NIFTY spot bars. Buy a weekly ATM CE when the trend flips up, and optionally a PE when it flips down. Exits use the held instrument.
- Strategies are plug-ins. Later strategy families (credit spreads, iron condors, calendars, regime-aware selection) are backlog, not v1. Interfaces for them exist (GreeksProvider, multi-leg intents are not built yet).
- Out of scope for v1: Greeks/IV module, strategy selector, regime-context module, multi-leg baskets, low-latency execution, full web UI.

## Architecture decisions

- One event-driven engine with four run profiles: backtest, paper, live, record. Only the data source, broker adapter and clock differ. Only the composition root knows the mode.
- Single process, single-threaded asyncio event loop with ordered, deterministic event delivery.
- The hub ingests, holds and serves market data. It does not compute indicators. A separate feature engine reads closed bars from the hub. The feature library is pure.
- Warmup: each feature declares its lookback. The feature engine takes the maximum across strategies, loads history, and releases data to a strategy only when its features are ready. Indicators carry across days except features declared session-reset (for example VWAP).
- Contracts are resolved once per intent. Retries and modifies reuse the resolved order. Exits use the held instrument_id.
- Brokers: feed and order brokers are independent choices. A broker session manager (spec 5.18) owns login and tokens.
- Safety: agents never use live credentials, never run live mode, never commit secrets.

## Data decisions

- The owner already holds 1-minute NIFTY option data for 2021 to May 2026 (source: decision 34). Its format, columns, timestamp convention, units and coverage have NOT been audited yet. Audit first (see "Data audit checklist" below).
- NIFTY spot and India VIX 1-minute history will be fetched from the broker's historical API and stored. For Zerodha, per public forum posts, minute data is limited to 60 days per request and 3 requests per second. These forum figures are unverified (decision 33). Confirm the plan includes the historical API, and test a short range first. Keep raw responses, then normalise.
- Futures history for expired contracts may be unavailable. Use a synthetic future (ATM strike + CE - PE) from option data as the futures-like underlying.
- Market data lives in Parquet partitioned by trade_date, underlying and (for options) expiry. Operational data (orders, fills, instruments) lives in SQLite at first.
- Conventions: ts_start is the bar start in UTC nanoseconds. Prices and strikes are Decimal. Volume is in units, not lots. Raw tables are sparse, with no silent forward-fill.
- Tables planned: reference (instruments with valid_from/valid_to, trading_calendar, expiry_calendar), market (spot_1m, futures_1m, options_1m, vix_1m, optional ticks), derived (atm_1m, chain_1m, greeks_1m by model_version), results (runs, orders, fills, trades, equity_1m), manifest.
- options_1m carries optional bid_close, ask_close, quantities, oi, and high_sec/low_sec (second of the minute when the high and low occurred) to resolve same-minute stop-versus-target ambiguity.
- Fill rules are set per backtest run, not in the schema: entry and exit price basis, signal-to-fill delay, slippage, and same-minute stop and target handling.
- Suggested history split: develop on 2021 to 2024, validate on 2025, keep 2026 as an untouched holdout. Weekly expiry weekday and rules changed during this period, so report results by year and check rule dates in exchange circulars.
- The recorder (spec 5.17) still runs every session, to capture bid/ask and exact timestamps and to cross-check the vendor data.

## Recorder scope (spec 5.17)

- NIFTY and SENSEX, ATM plus or minus 30 strikes, CE and PE, for weekly, next weekly and the next monthly expiry not already included (de-duplicated by date). Also spot, near-month future and India VIX.
- As of 20 December 2026: NIFTY weekly expiry on Tuesday, SENSEX weekly expiry on Thursday. Always take expiry dates from the instrument dump and calendar, never from a weekday rule.

## Tooling and working method

- Built with Claude Code (Pro plan) on Windows, project folder C:\Code\TradingSystem.
- One task card per session. Review the diff, run pytest, ruff and mypy, then commit.
- A Claude Code session does not remember earlier chats. Anything it must know belongs in CLAUDE.md or docs/.

## Phase 0 decisions (30 December 2026)

Where one of these changes an interface, the task card that implements it also updates
interfaces.py, the specification and the tests. Until then these decisions override the older text.

1. Git: the repository at C:\Code\TradingSystem has a baseline commit. Do not run `git init`; if
   `git status` says it is not a repository, stop and ask. CI: `.github/workflows/ci.yml` runs
   ruff, mypy and pytest on Python 3.11 and 3.12.
2. Task order: P0-1, P0-2, P0-4, P0-3, P0-6, P0-5, P0-7. Nothing is implemented until the owner
   approves the task cards.
3. Calendar data: never invent holidays or expiry dates. P0-5 builds the interface, a loader for
   versioned data files (CSV or YAML) and tests using clearly labelled FAKE data. The owner will
   supply real NSE and BSE holiday lists later. Calendar files are committed in `config/calendars/`.
4. The composition root is `src/trading/app/engine.py`, so core imports nothing else.
5. Event bus: one global FIFO queue drained by a single dispatch loop. Handlers are synchronous. An
   event published inside a handler is queued and delivered after the current event finishes (not
   re-entrant). Subscribing to a type also receives its subclasses (isinstance). `subscribe()` gets
   a keyword-only `critical: bool = False`. A failing non-critical handler is logged and does not
   stop others; for strategies, the strategy is disabled and an alert raised. If a critical handler
   (risk, portfolio, order manager, journal) fails, publish `SystemAlert(CRITICAL)` and call a fault
   callback set by the composition root (later wired to the kill switch). Approved interfaces.py
   change.
6. Clock: `call_at` returns a `TimerHandle` with `cancel()`. Same-timestamp timers fire in
   registration order. A timer in the past fires on the next dispatch. `SimClock` has
   `advance_to(ts)`, called only by the replay feed, never backwards; it fires due timers in time
   order. Approved interfaces.py change; update the tests.
7. Calendar: add `session(exchange, day) -> TradingSession | None`, `previous_trading_day` and
   `next_trading_day`. The name is TradingSession (Session is the broker session). The underlying to
   exchange mapping (NIFTY to NSE, SENSEX to BSE) comes from calendar data files. Approved contract
   change.
8. Runtime dependencies: pydantic (v2) and PyYAML. Logging is stdlib `logging` with a structured
   formatter. run_id format: `<mode>-<YYYYMMDDTHHMMSSZ>-<8 hex chars>`.
9. The session manager implementation is in `src/trading/sessions/`. Feeds, instrument loaders and
   brokers receive the `SessionManager` interface from core.
10. Execution may import storage (specification section 6 wins).
11. Expiry rules are data (versioned files per underlying). `Calendar.next_expiry` computes from the
    rules and holidays. When the instrument master exists (Phase 1), cross-check and flag
    mismatches; the master wins on conflict. Phase 0 uses FAKE rule files.
12. Add a `SecretsProvider` interface to interfaces.py: `get(name) -> str`, raising
    `SecretNotFound` if missing. `EnvSecretsProvider` reads environment variables. Values are never
    logged and are excluded from repr. Engine needs no interface. Approved contract change.
13. `.gitignore` ignores `/data/` (the root market-data folder only), not every `data/` folder.
14. Recorder timing: the implementation plan wins. P6-1 and a minimal P6-3 are pulled forward to
    follow phase 2. Specification section 12 is updated to match.
15. `core/config.py` is a pure schema (mode is just a field). The profile guards (live confirm flag,
    backtest and paper reject real brokers and trading credentials, record rejects strategies and
    order brokers, namespace uniqueness) are in `src/trading/app/profiles.py`, so only `app/` checks
    the mode. A config containing an api_key, token or password field is rejected.
16. `FeedAdapter`, `MarketDataView` and `PortfolioView` are in `core/interfaces.py`, so the
    dependency table is a plain package-level allow-list: hub imports nothing from feeds, features
    nothing from hub, execution nothing from hub or portfolio, portfolio nothing from hub.
17. `Clock.call_at` gets a keyword-only `critical: bool = False`. A failing critical timer
    (square-off, risk) publishes `SystemAlert(CRITICAL)` and calls the same fault callback as the
    event bus. Approved interfaces.py change.
18. After a critical failure, a handler raises one alert, not one per later event, until the fault
    callback resets it.
19. `__main__.py` may import only `app`. `tools/` may import any module. Nothing imports `tools`.
    `tools/` follows the same lint rules as everything else (no Mode comparisons, no
    `datetime.now()`).
20. Fail-safe dispatch: after a critical failure, or a fault callback that raises, the event bus is
   faulted and delivers only to critical subscribers. Non-critical subscribers receive nothing,
   including events already queued; those are held and delivered after the reset. A full queue and
   a failing critical timer count as critical failures. `reset_fault(source)` takes one source, and
   the bus stays faulted until every faulted source is reset. The held backlog is bounded by the
   maximum queue depth: everything queued when the fault happened is kept, and if the backlog fills,
   newer events are not delivered to non-critical subscribers (logged at CRITICAL and counted).
   Critical subscribers are never refused events because of the backlog.
21. Fault handling around the bus.
   - Critical-subscriber principle: a handler is critical if the system cannot get flat safely, or
     cannot tell the owner what happened, without it. Draft list. Critical: kill switch and risk,
     order manager, broker adapters, portfolio, journal and recorder, alert sender. Non-critical:
     strategies, features, entry resolver, reporting. The market data hub is critical
     (decision 59). At the composition root every subscription states `critical` explicitly (no default),
     and a test lists them.
   - The fault callback sends the human alert directly (log and notifier), not only via the bus.
   - Backtest and paper: any critical fault ends the run as FAILED, with no automatic reset. Live:
     `reset_fault` is called only for an explicit operator action, never automatically.
   - While faulted or kill-switched, the risk engine and order manager reject any order that does
     not reduce exposure; only cancels and flatten orders pass. Human review required.
   - After a reset in live, warmup gating re-opens before strategies act again.

22. Timers in the faulted state (30 December 2026). Both clocks take a `faulted` callable, normally
   the bus's `faulted` property. While it returns True, non-critical timers are dropped with a
   CRITICAL log and critical timers still fire. A dropped timer is not run after a reset.
   If the failure reporter raises for a critical timer, the clock sets `reporter_failed` and drops
   non-critical timers from then on, whatever `faulted` says. The engine treats this as a bus fault
   and stops.
23. Flatten path. The code that turns a kill-switch flatten request into orders is critical. It uses
   the held instrument ids, never the entry resolver. Human review required.
24. Periodic timers (30 December 2026). Infrastructure timers (bar close, session open and close,
   square-off) are critical. Strategy timers are non-critical, are dropped while faulted and do not
   re-register by themselves after a reset: the strategy re-arms them in its own resume step, after
   warmup gating re-opens.
25. End-of-day square-off (30 December 2026). It is a system safety net, not strategy logic. A
   critical square-off timer owned by the risk/OMS side builds the exit orders itself from held
   instrument ids on the flatten path (decision 23), never through a strategy or the entry
   resolver. Strategy time exits stay with the strategy and stop while faulted. Human review
   required.
26. Reporter failure callback (30 December 2026). Both clocks take `on_reporter_failed`, called
   once on the first reporter failure; `reporter_failed` stays. No Clock interface change. The
   engine wires it to stop immediately.
27. Reduce-only exits (30 December 2026). Every exit order is reduce-only. The order manager
   rejects any order that would take a position past flat. The end-of-day safety net sends only
   the held quantity minus the quantity in working exit orders; stale working exits are cancelled
   at safety-net time and the remainder flattened. The strategy exit time (proposed default 15:15)
   and the safety-net time (proposed default 15:20) are config values, not constants. Both are
   unverified against the broker's own auto-square-off time. Human review required.
28. Secrets by role (30 December 2026). The session manager loads secrets by role, with the role
   in the secret name (DATA_<broker>_..., TRADING_<broker>_...), so a data feed cannot read
   trading keys. This is a real separation only if the broker issues separate read-only
   credentials, which is not verified. Human review required.
29. Safe exception messages (30 December 2026). Exceptions that inherit `SafeMessageError`
   (core/errors.py) promise their message never contains a variable value: no data value, secret,
   outside response or other exception's text. Names (of fields, secrets, types, files), enum
   members and configured limits are allowed. The logger writes their message through its
   redaction. ConfigError, ProfileError, SecretNotFound and QueueFullError inherit it. Every other
   exception is logged by type and stack frames only.

30. One-off expiry moves (30 December 2026). The calendar file format cannot write a one-off move
    of a single expiry, only rules and holidays. Phase 1's instrument-master cross-check covers it
    (decision 11: the master wins).
31. Calendar data (30 December 2026). The files in `config/calendars/` cover 2021 to 2027 (they
    first covered 2027 only). The owner has checked 2027 against the NSE circulars, for NSE
    sessions and the NIFTY expiry rule. 2021 to 2026, BSE (dates copied from NSE) and SENSEX are
    not checked. Regular hours 09:15-15:30 are the owner's
    choice and not taken from a circular. The 29 October 2027 Muhurat session is left out
    until its timings are announced.
32. Live-readiness items (30 December 2026). All must be done before the live profile is allowed
    to start. None is built yet. Human review required.
    (a) Live refuses to start with a fake notifier; a real notifier is required.
    (b) In live, a clock reporter failure (decision 22) must force the event bus into the faulted
    state, so that critical handlers (kill switch, journal) still run, instead of halting all
    dispatch. The backtest behaviour stays as it is: nothing more is delivered.
    (c) A rejected session must not block the event loop (owner, after the P1-5 review).
    `ensure_valid` does its network check off the loop thread, and applies the state change and
    publishes its events on the loop thread, because the bus is single-threaded. **It must be done
    before feeds are wired**, which is earlier than live: paper and record use feeds too.
    Also from the P0-7 review: `kill()` tells the owner once, like a fault, and still logs. A
    failing notifier does not stop the kill.

## Phase 1 decisions (30 December 2026)

Where one of these changes an interface or differs from the specification, the task card that
implements it also updates the code, the specification and the tests. Until then these decisions
override the older text.

33. First broker: Zerodha (Kite Connect), confirmed by the owner. Nothing about Kite is assumed.
    Plan features, rate limits and historical-data inclusion are **unverified** until read from
    Zerodha's own documentation (P1-6). Figures from forum posts or other sites count as
    unverified. Second broker: deferred. P1-7 waits until one is chosen.
34. Historical data.
    (a) 1-minute NIFTY option data, January 2021 to May 2026: the owner holds it as a zip of about
    980 MB, downloaded from a third-party public Google Drive folder. Its provenance and terms are
    **unknown**. It is a research dataset until audit task A-1 passes. A-1 is the audit against the
    data audit checklist below (card `task-cards/A-1-data-audit.md`, decision 42). The 2026 holdout is therefore
    January to May.
    (b) NIFTY spot and India VIX 1-minute history are to come from Zerodha's historical API. That
    the plan includes it is unverified.
35. Instrument list: one shared reference database outside the run folders. It is read-only for
    runs and written only by the daily refresh task, its one writer. Each backtest records the
    snapshot id in its manifest. This is an exception to specification 5.14 (no shared namespace,
    mode and run_id on every record) for this reference data only.
    Amended the same day (decision 41): the historical importer, as a second writer, is deferred to
    the data phase.
36. Live-readiness, in addition to decision 32: paper and live refuse to start unless the calendar
    covers at least the next 60 days. Not built yet. Human review required.
37. The real login is run by the owner, following `docs/runbook-m1-login.md`. The owner supplies
    redacted sample instrument dumps. Agents never use live credentials.
38. Contract changes approved in principle, each to be listed in its task card and reviewed before
    code: an as_of date on `from_broker`, a tick-size query (both P1-3) and a storage interface
    (P1-1).
39. Phase 1 card order: P1-1, P1-3, P1-6, P1-2, P1-5, P1-4.
40. Still open: the items listed under "Open decisions" below.

41. Scope of Phase 1: reference data for **current** contracts, from the Zerodha dump only. One
    writer to the instrument database, the daily refresh. Runs stay read-only. Backtests build
    canonical ids for expired contracts from the data folder, the strike and the side, without the
    instrument database. The historical importer and a second writer are deferred to the data
    phase. Where a historical backtest gets its strike list, and what its manifest records as the
    snapshot id, is a data-phase design item (see "Open decisions").
42. Audit A-1 (the owner's 2021 to 2026 NIFTY option data) is not part of Phase 1. It is a separate
    pre-backtest task, not implemented now. What was seen in one sample expiry folder is recorded in
    its card, to be confirmed.
43. Lot size in historical backtests is fixed: NIFTY 65 and SENSEX 20. It is a backtest config
    setting (`lot_size_policy: fixed`, with the two values), not instrument data. There is no lot
    size history file. Paper and live take the lot size from the broker dump and refuse the fixed
    policy. The run manifest records the policy and the values. Volume and OI are treated as units
    and are never converted by lot size for historical data.
    Updated: card P1-9 builds the config setting and the refusal. The manifest entry stays in the
    backtest phase.
44. Storage: SQLite for the reference database and run databases, behind the storage interface, so
    that Postgres remains possible later. Runs open the reference database read-only.
    `InstrumentRecord` and `InstrumentSnapshot` are approved in principle as frozen dataclasses;
    P1-1 lists their fields for review before code. Specification 5.14 is updated together with the
    P1-1 code.
45. Decision 36 is built by a new card, P1-8. The error names the calendar file and the date. 2028
    calendar files must be added before 2 November 2027.
46. Credentials (amended 30 December 2026). Working assumption until verified: **Zerodha issues
    no read-only Kite credential**; P1-6 still checks its documentation for one.
    - Backtest builds load no credentials.
    - Record and paper load `DATA_` credentials only, and treat them as able to place orders. The
      profile guard refuses any `TRADING_` secret in those profiles.
    - The market-data path cannot place orders: by its code and by the endpoint allow-list
      (decision 48). Paper's order path is the simulator.
    - Automating the daily login is blocked until Zerodha's terms are checked; until then the
      owner logs in by hand.
    - Milestone M1 says "data-only code path" in place of "read-only credentials".
    Human review required.
47. Confirmed: decisions 33, 38 and 39 stand. SQLite or Postgres is settled (decision 44). What is
    still open is listed below.

48. Network access. In the market-data path exactly one module may use a network library. It
    allows only listed read-only endpoint paths, and the calls that log in, and refuses everything
    else. P1-6 lists the data endpoints from Zerodha's own documentation; P1-5 builds the module
    and its tests. Human review required.
49. Manual login. "Unattended" is removed from milestone M1 for now. With no valid session the
    daily refresh raises OPERATOR_NEEDED and an alert, with no retry loop.
50. Approvals. P1-6, P1-8 and P1-1 are approved to implement, in that order. P1-3, P1-9 and P1-5
    are approved with changes and wait for the owner's go-ahead. P1-2, P1-4 and P1-7 are not
    approved.

51. Zerodha data and terms (owner, 30 December 2026). The owner uses Zerodha live ticks for
    paper and live, and stores Zerodha ticks and candles (record profile and history import), as
    specification 5.17 says. **Accepted risk:** terms 2a, 4b and 2e (quoted in
    adapter-notes/zerodha.md) may not allow this. If Zerodha objects, API access may be revoked,
    which would also stop live ordering. The owner will ask Zerodha in writing. Nothing waits for
    the answer: no card or task is gated on it.
    Mitigations, to be built into the storage cards:
    - Every stored tick and candle carries its source (`zerodha`), so that it can be purged.
    - Stored data stays private, is never committed to git and is never redistributed. Test
      fixtures are made-up rows, not extracts of Zerodha data.
    - The market-data feed stays behind `FeedAdapter`, so that another vendor can replace it
      without changing paper, live or the engine.
    Automating the login is not covered by this decision and stays blocked (decision 46).
52. Reviews (owner, 30 December 2026). The P1-6 notes, P1-8 and P1-1 are approved; P1-1 is
    hardened in a follow-up commit. P1-3, then P1-9, may be implemented. The fixed lot size policy
    is allowed in backtest only: record, paper and live refuse it. P1-5 is a card update only,
    with the network interface and allow-list for review: a thin transport of our own, not the
    kiteconnect library, in the market-data path.
53. P1-5 network design approved, all four points (owner, 30 December 2026), with additions: the
    candle interval is an enum; the transport enforces the per-call key limits; responses are
    size-capped and every call has a timeout; the instrument loader caps the decompressed size;
    TLS uses a default verifying context; websockets must have redirects, environment proxies and
    URL logging off, with a frame cap and an open timeout; the rate limiter uses the injected
    clock; repr and str never show the key or token. The later live order adapter gets its own
    order transport and allow-list, and checks that a contract is still listed before ordering.
54. P1-10 login command approved with changes (owner, 30 December 2026). Two steps: Step A logs
    in, saves the raw dumps and logs out; Step B, after P1-2, parses and saves the snapshot. The
    command is the daily refresh run by hand. Step B refuses to save if any of the four exchanges
    parses to zero rows or the total count drops more than 20% against the latest snapshot. The API
    key may be shown in the login page line only. The owner runs the command in a separate
    PowerShell window, never in one where Claude Code runs.
55. P1-2 approved with the facts of the first real dump (owner, 31 December 2026), recorded on the
    card: `instrument_token` is the key, `exchange_token` is not unique and is never used,
    `tradingsymbol` is never parsed, indices are classified by segment, a config file links an index
    to the underlying name of its derivatives, and the whole dump is kept.
56. Review of P1-2 and P1-10 step B (owner, 31 December 2026). One rejected row of NIFTY,
    BANKNIFTY or SENSEX fails the load. INDIA VIX is linked; other indices when a strategy needs
    them. lot_size and tick_size raise for an index. A refused or failed snapshot keeps the raw
    files. `--snapshot` becomes the default only after the owner's first real run; then raw files
    need `--keep-raw`. The command is run after 08:30 IST, once per day.
    Follow-up (31 December 2026): that run worked (67,190 instruments saved, none rejected), so
    the snapshot is the default and the `--snapshot` flag is removed. A dump without NIFTY 50,
    NIFTY BANK or SENSEX fails the load; a missing INDIA VIX is a warning.
57. P1-4 approved (owner, 31 December 2026), without scheduling. Paper, record and live refuse
    to start when today is a trading day per the calendar and the latest snapshot was not taken
    today (IST) at or after 08:30 IST. The 08:30 is a named constant, unverified (Zerodha's page
    says "around 08:30"). No check on a non-trading day; backtest is never refused; the error names
    the snapshot date. The 20% and 0.1% limits stay constants; revisit after a week of real runs.
    The versioned store is enough for the daily chain: the recorder archives prices, not chains.
    Not now: scheduling (login automation, hosting and token persistence are open).

## Phase 2 decisions (1 January 2027)

Owner and architect. Where one of these changes the specification, the specification says so.

58. P2-1 approved, with the late-tick rule as proposed: a closed bar is never changed or
    republished; a late tick is left out of bars, still journaled, and counted. The boundary timer
    waits a grace period, a config value set after the lag has been measured.
59. P2-2 approved. The market data hub is a **critical** subscriber (this settles the point left
    open in decision 21).
60. P2-3 approved. The journal is JSON lines. Bars that overlap a time the process was down are
    dropped, not marked. Later item: note the disk size of a day's journal, and compress a journal
    after a compaction of it has been verified.
61. P2-4 approved. pyarrow is a new runtime dependency, pinned. Shared market data lives in
    `data/market/`, read-only for runs, with the config value `storage.market_data`. A bar built
    from two sources records every source, and purging a source removes each bar that includes it.
    The `MarketDataStore` signatures are shown to the owner before any code.
62. P2-5 approved.
63. P2-7 approved with a made-up day.
64. P2-6 approved with changes: import everything the API allows; 12 months is the first target.
    The 2026 holdout is enforced at the backtest level, not at import. The owner verifies the 2026
    NSE holidays first. In P2-1, P2-4 and P2-6 the place where a start-stamped candle becomes an
    end-stamped `BarEvent` is named and tested.
65. A-1 may run at any time in Phase 2. D-1 waits for it.
66. Build order: P2-6 step A (the probe and fetch, and `runbook-history.md`), then P2-1. Step A
    follows the login command's rules: a separate PowerShell window, hidden input, no secret or
    URL printed or logged, logout always, raw responses saved under `/data/` unchanged. Agents
    never run the fetch against Zerodha.
67. **Verified by the owner's probe and fetch, 1 January 2027** (NIFTY 50 and India VIX, 1-minute,
    and only this): the history is available; it goes back to 2015-01-09 (nothing 15 years back); a
    candle is stamped with the **start** of its minute (first 09:15, last 15:29, 375 a day); a
    candle has six values; index volume is zero; one request returns at most 60 days (60 worked, 90
    failed with `TransportError`; the API's own message is not known); 1,107,423 candles of NIFTY50
    and 1,107,036 of INDIAVIX were saved. Still unverified: whether past candles are revised later.
    Spot index bars therefore have volume 0.
68. The fetch warns of a range, other than the oldest, whose first candle is more than 5 days after
    its start, or that has none, and counts the warnings. The probe calls a range whole only if it
    starts and ends within 5 days. The session setup of the history command repeats the login
    command's on purpose.
69. **A history day is stored only if the calendar explains it** (amended by the owner, 1 and 2
    January 2027).
    - Within the calendar's years (from 2021): a session of the calendar or a listed special
      session.
    - Before them, with no calendar: a weekday, 09:15 to 15:30.
    - Any other day with candles is reported by date with weekday, candle count and first and last
      candle time, never a price, and is not stored. This alone does not fail the check or the
      store.
    - The rule applies to the whole day: one candle outside the session leaves the day out, and the
      report says how many were outside. Days after the calendar ends are not explained either.
    - Off-minute and high/low days stay refused: nothing is rounded, repaired or accepted.
70. The market data hub (card P2-2), proposed for the owner's review. Bars that close together are
    published lower timeframe first, then by instrument id. Only a tick of the clock's day, inside
    its exchange's session and with a positive price, is served or built into bars; the others are
    counted. Higher timeframes are registered before the first tick, and every one is built for
    every instrument that ticks. The replay keeps NSE hours until instruments come from the master,
    so a backtest now needs the calendar. Defaults in `hub` (grace 1,000 ms, quote age 5,000 ms,
    1,000 recent ticks, 500 closed bars) are placeholders, not measurements.
71. The journal and restart (card P2-3), **for human review**. Only raw ticks are journaled. The
    writer is a clock timer, not an asyncio task, and forces each batch to disk; its cost is not
    measured. After a failed write the journal writes nothing more until a restart. A restart
    publishes no bars. The process counts as down from (batch wait + bar grace) before the arrival
    of the last journaled tick, or from the start of the day if there is none, until it came back;
    bars overlapping that time are dropped, and the time is kept in `_gaps.jsonl` so that a later
    restart drops them too. So any real restart loses the bars that were forming, and may lose one
    that had just ended. Amended by the owner, 1 January 2027, with: a test that kills a real
    writing process; one warning and a counter for a flush over 50 ms, and the slowest flush kept;
    and the rule below.
    After a restart a strategy sees a missing bar and must decide what to do (default: stay flat
    until N bars have re-formed). A feed outage while the process is up is the same kind of hole
    (P6). Written into card P4-1.
72. Market data store and compaction (card P2-4), proposed for the owner's review. Only options
    are partitioned by expiry. A write replaces whole (underlying, expiry) partitions, so a writer
    supplies all their instruments and timeframes at once. A per-date manifest makes a write
    atomic; there is one writer at a time. Compaction takes NFO to keep NSE hours and BFO BSE
    hours. It keeps a bar only if the day's last tick arrived (batch wait + bar grace) after the
    bar ended, so the last minute is left out when no tick arrives after the close. A purge removes
    stored data only, not journals or saved responses.
73. Calendar, 2021 to 2026 (owner, 1 January 2027). 2024-01-22 is a holiday (NSE circular of
    19 January 2024, to be confirmed by the owner). The special sessions with one window are in
    the NSE file: 2021-11-04, 2022-10-24 and 2023-11-12 derived from candles, circular not yet
    checked; the others checked by the owner. NSE sessions of 2021 to 2026 count as checked
    against 1-minute index history (1 January 2027); BSE does not. 2024-03-02 and 2024-05-18 wait
    for a format that holds two windows. The history checker keeps a list of known refused ranges
    and fails only on new refused days; refused days stay refused.
74. Special session kinds (owner, 1 January 2027): regular, muhurat or dr_drill. A backtest leaves
    out muhurat and dr_drill days by default, with a config switch to include them (not built).

75. **Writes, writers and clean stops (review of P2-4).**
    - The hub takes an optional `on_closed` callback: every closed bar it keeps, with its sources.
    - A market data write that would leave a partition with fewer rows is refused unless
      `allow_shrink` is given. **Contract change:** `write_bars` and `write_ticks` take the keyword
      and return `WriteCounts` (core/models.py).
    - One writer, by `writer.lock` in the market data folder, held for each write or purge. A stale
      lock is removed by hand.
    - A run that finishes or is stopped writes `_stop.jsonl` after its last flush. A killed, failed
      or crashed run does not. Compaction counts the day as heard to the later of the last tick and
      the marker. **Needs human review:** a run that ends "cleanly" because its feed went silent
      would mark a bar it did not hear to the end; a live feed (P6) must record that as a gap.
    - Compaction refuses a day with ticks and no calendar session.

76. **Storing the index history (P2-6 step B).**
    - `import_history store` is offline and writes every accepted day to `BROKER_HISTORY`, source
      `zerodha`, one write per day and index.
    - A refused day is not written, known or new. Only a new one fails the run.
    - A day the calendar does not explain is not written, and is counted (decision 69). Listed
      muhurat and dr_drill days are written: leaving them out is the backtest's job (decision 74).
    - A day that would shrink stops the run; the days before it stay stored.
77. **A special session has a kind and may have a pause.**
    - `TradingSession` (a contract) gains `kind` (`regular`, `muhurat`, `dr_drill`; normal days are
      regular) and `pause` (default none). `Calendar.session` is unchanged.
    - The file keeps one entry per date. `kind` is required on a special session, `pause` optional.
    - Nothing trades in the pause: ticks there are out of session, bars before it end at it, and the
      bars after it align to the second window's own open.
    - NSE gains 2024-03-02 and 2024-05-18 (`dr_drill`, 09:15-10:00 and 11:30-12:30). The owner notes
      5% price bands and no intraday products at brokers on those days; the calendar holds neither.
78. **BSE special sessions** (owner, 2 January 2027). The BSE calendar has the same special
    sessions, hours and kinds as the NSE one; the owner confirms that SENSEX candles show them.
    BSE 2021 to 2026 sessions are marked as checked against SENSEX 1-minute history on 2 January
    2027. The holidays are still copied from NSE and no BSE notice has been read. Known issue:
    SENSEX 2022-08-09 has 4 candles on a holiday; they are not stored.
79. **A silent live feed is a gap** (owner, 2 January 2027). It must be recorded as a gap in the
    journal before a clean stop can be trusted (decision 75). Written into draft card P6-1.
80. **P2-5 as built** (2 January 2027). Choices made while building the approved design:
    - Recorded ticks of one instant keep their stored (arrival) order; they are not re-sorted by
      instrument id, which would differ from the live-style run. Stored bars of one instant come by
      instrument id.
    - A bar replay publishes a 1m bar after the bar grace (at least one microsecond), so that all
      the bars of one minute close together, lower timeframe first. The timers run that long past
      the last bar of the data. A tick replay stops at the last tick, as before, and leaves its
      last bar forming.
    - The engine gives stored bars to the hub by a direct call, not over the bus, where the hub
      itself publishes bars. A failure there fails the run like any critical handler.
    - A bar from two sources reaches the hub with its last source only; this matters for purging
      and compaction, which do not read from a replay.
    - The backtest takes a replay source and an instrument list from its caller. No config field
      names days or datasets yet, so the command line still runs the fake ticks.
    - Sessions come from the calendar (2021 on), so a replay of stored history before 2021 fails.
    - Not done: an instrument subscribed during a day is delivered from the next day. Strikes
      added as spot moves will need more than this.
81. **P2-7 as built** (2 January 2027).
    - The made-up day is 4 January 2027: NIFTY spot and three options, about 3,450 ticks. The
      option expiry and strikes are invented; nothing in it is broker data.
    - The expected bars were written by `tests/golden_replay/day/reference.py`, which does not use
      the hub. The test keeps checking the committed file against it, not only once.
    - "A restart in the middle gives the same bars" cannot hold for bars the outage touches: they
      are dropped (decisions 60 and 71). The test requires every other bar to be identical and
      none to differ. In the quiet minute every 1m bar is kept; the 5m, 15m and 1h bars around it
      are dropped. Confirmed by the owner (decision 82).
    - The comparison covers bars only. Features, intents and fills join it in later phases.
82. **Owner, 2 January 2027, on the review of c273588 to 21cb0e1.**
    - Approved: the P2-5 engine changes, P2-7, and the calendar changes of c273588 and 91e9585.
    - Confirmed the restart reading of decision 81: the bars the outage touched are dropped, every
      other bar is identical.
    - Days before 2021 that the calendar does not explain stay out; they are not listed as special
      sessions.
    - BSE 2021 to 2026 counts as verified sessions in `instruments/checks.py`, checked against
      SENSEX 1-minute history. BSE 2027 does not.
83. **Tick grace and bar delay in the hub** (2 January 2027, on the owner's instruction).
    - `MarketDataHub.on_bar` no longer overwrites the tick grace. The grace stays the configured
      value (`tick_grace`); the boundary timer has its own wait, which becomes `bar_delay` once a
      stored bar has been fed.
    - The two differ only with `bar_grace_ms: 0`, by one microsecond: there is one boundary timer,
      so after the first stored bar the tick bars of a mixed run are closed after the bar delay
      too. Also with no grace, a first stored bar that arrives at a boundary a tick has already set
      a timer for is counted late.

84. **Owner, 2 January 2027: the five commits 0285926 to 454b21d and the Phase 3 drafts are
    approved, with decisions 85 to 92.**
    - `Feature.requires` is an instance property (**contract change**), so that a feature can name
      the parameters of what it needs: `supertrend(10,3)` returns `("atr(10)",)`. The default is
      `()`. `update()` gets the outputs of those features in `deps`, keyed by the same labels.
    - Build P3-1, P3-2 and P3-3, then stop for review. Not P3-4 or P3-5.
85. **M3 reference** (owner, 2 January 2027).
    - An independent calculation in `tests/` that does not import the library, and a worked
      Supertrend example checked by hand and committed as numbers.
    - The trend starts on the first bar with an ATR: up if the close is above hl2, else down;
      `flipped` is false.
    - The owner compares flip times, not values, with their chart after the first week. The
      chart's ATR method is still unknown. (Since checked on four days: decision 111.)
86. **Warm-up** (owner, 2 January 2027).
    - A series is warmed with the larger of `warmup()` and a config value, default 500 bars.
    - Startup refuses a warm-up longer than the hub's `closed_bars`.
    - Muhurat and dr_drill days are left out of warm-up and of backtests.
    - For card P3-4; not built yet.
87. **Missing bars, the strategy's side** (owner, 2 January 2027). **Human review** when built.
    - Feature outputs carry `bars_since_gap` (card P3-4).
    - After a gap, exits stay allowed for a held position; entries wait.
    - A strategy compares `trend` with the position it holds, not `flipped`.
    - N, the bars an entry waits for, is a config value. Default: 2 bars of the strategy's signal
      timeframe. To revisit in paper trading.
    - "No entry while `bars_since_gap` < N": with N = 2, the first bar that may enter is the third
      after the hole (`bars_since_gap` 0 and 1 wait).
88. **Fills on stored bars** (owner, 2 January 2027). **Human review** when built (cards P5-4 and
    P5-8).
    - MARKET fills at the open of the first 1m bar at or after the signal bar's end, with
      slippage. LIMIT as the P5-8 card proposes.
    - STOP waits for a trigger price on `OrderIntent`, which v1 does not have.
    - A config value `fill_delay_bars`, default 0. Every strategy evaluation also runs at delay 1.
89. **Boundary order and a failing feature engine** (owner, 2 January 2027). For card P3-5.
    - The order of bars at one boundary (shorter timeframe first) is accepted and documented. v1
      acts on the bars of its own signal timeframe.
    - A failing feature engine closes the readiness gate and raises an alert.
90. **Wording of P3-1** (owner, 2 January 2027): the two forms of a feature use the same decimal
    context and the same order of operations, so both forms match exactly. Not "never rounded".
91. **Live bars against Zerodha's history** (owner, 2 January 2027): after recorded days exist,
    compare the 1m bars built from live ticks with Zerodha's 1m history for the same day (card
    P6-1).
92. **Owner, 2 January 2027, on the calendar data:** confirmed the 2026 NSE holidays, the
    2024-01-22 holiday and the 2021 to 2023 Muhurat sessions. The circulars were not read.
93. **P3-1 and P3-2 as built** (2 January 2027). Choices made while building; **the owner has not
    confirmed these**.
    - One decimal context for both forms: 28 digits, half even.
    - Warm-up: `sma(n)` n bars; `ema(n)`, `atr(n)` 5n; `supertrend(p,m)` 5p. Outputs are None until
      their value is defined, which is earlier than ready.
    - The true range of the very first bar is high minus low, and is part of the ATR's seed.
    - The close is compared with the final band of the same bar, not of the bar before. Charting
      scripts differ in this, which can move a flip by a bar. **Verified** against the owner's
      chart on four days (decision 111).
    - The reference in `tests/features_reference.py` works in exact fractions, so it agrees with the
      library within 1e-15, not digit for digit. Trend and flips agree exactly. The two forms of
      the library agree exactly.
    - `tools/check_features.py` compares the two forms over stored 1m history (counts only). It does
      not compare with the reference or the chart.
94. **P3-3 as built** (2 January 2027). Choices made while building; **the owner has not confirmed
    these**.
    - A name has one written form: `supertrend(10,3.0)`, `sma(020)` and names with spaces are
      refused, so one series cannot be asked for twice under two names.
    - A period has at most 6 digits; a multiplier at most 6 before and 6 after the point.
    - A `Need` with no features still appears in the registry's series, so that its bars are
      registered with the hub.
    - The registry does not check timeframes; the hub's `register_need` does.
95. **Review of c04ef94..a009990** (owner, 2 January 2027): P3-1, P3-2, P3-3 and decisions 84 to 94
    approved. In particular: the close is compared with this bar's final band (decision 93, kept);
    with N = 2 the third bar after a hole is the first that may enter (decision 87); and the
    architect confirmed the worked example independently.
96. **A-1 as run** (2 January 2027; report `data-audit-options.md`). The owner's prompt is taken as
    the card's approval. Choices made while building and judging; **the owner has not confirmed
    them**.
    - The zips were read in place, not unpacked (the card said unpack; the prompt said stream).
    - Near the money is within 1% of the day's median stored close, far is 5% or more. Days before
      2021 count as sessions where the stored history has them, 09:15 to 15:30.
    - Timestamps are bar starts, IST (spot comparison and parity agree).
    - `20250925` and `20251224` are judged to be the 30 September and 30 December 2025 monthly
      contracts under another date. This is an inference from the data, not a checked fact.
    - Found: strikes exist only near each day's spot; before 2024 weekly zips hold 4 or 5
      sessions; OI is negative in nine zips of March to May 2026.
    - Nothing was imported or stored and no calendar was changed. Whether the data passes is the
      owner's decision.

97. **A-1 approved; the option data passes, for research only** (owner, 2 January 2027; commits
    e023a56, 9057c04 and 6ffbaf8 approved). It passes with the limits of the audit. Results from it
    are never the only basis for live money: final validation is on our own recorded data. The data
    is kept private.
98. **Files left out** (owner, 2 January 2027): `20250925`, `20251224` and the two futures files.
99. **A held contract with no row at an exit minute is "unpriceable"** (owner, 2 January 2027).
    **Human review** when built. No price is invented. It is closed at intrinsic value from the
    stored spot (stated as a lower bound for a long option) and counted. Results are reported with
    and without such trades, and a run where more than 1% are unpriceable is flagged. An entry with
    no row at the decision time is skipped and counted. Where the strategy can leave the window,
    refuse up front.
100. **Row rules for any import of this data** (owner, 2 January 2027). OI is not used at all. Drop
     rows with a zero or negative price, invalid OHLC, negative volume, non-zero seconds, a 15:30
     stamp, or a timestamp after the contract's expiry. Keep the first of duplicate timestamps.
     Count every drop. The rules are fixed now, since 2026 is the holdout.
101. **A contract's expiry date is the calendar's, not the file name's** (owner, 2 January 2027). In
     the week of 2021-11-04 the weekly expiry was Wednesday 2021-11-03: the calendar is right.
102. **PnL in backtest reports** (owner, 2 January 2027) is in premium points per lot (corrected from "index
     points", decision 116), with rupees at
     the fixed policy lot as a second column. Before 2024 the next expiry has no data on the day of
     an expiry, so a backtest reports the days where the expiry-day rule could not be tested.

103. **P3-4 and P3-5 as built** (2 January 2027). Choices made while building (confirmed
     by the owner, decision 104):
     - A feature is ready after the larger of its own warm-up and `features.warmup_bars` bars of
       its series. Another feature on the same series does not delay it.
     - The stored history is passed to `build_engine` by its caller (the store and the dataset,
       default `broker_history`). No command passes it yet.
     - A need with bars and no features is allowed; there is then nowhere to carry
       `bars_since_gap`.
     - `close_gate` has no caller, since nothing calls `reset_fault`.
     - A failing feature stops all features for the rest of the run, including any a future exit
       rule would use. The run goes on, and a backtest ends FAILED.
     - Connecting a strategy to its gate is card P4-1.
104. **Review of P3-4, P3-5, D-1, P5-7 and P5-8** (owner, 2 January 2027). All approved.
     1. Decision 103 is confirmed as built.
     2. **D-1:** rule 2 (a strike is a candidate once a bar of it has closed by t on that day).
        The ATM maximum distance is 100 points, fixed now, and the run reports the entries skipped
        because of it. `PremiumTarget` is refused in a bar replay. The dataset id hashes the files'
        contents as well as their names and sizes.
     3. **P5-7:** approved. A new `BarDataset.OPTION_HISTORY` and source tag `optionhistory`.
        `InstrumentRecord` gets a real field `synthesised: bool = False` (contract change; the card
        lists every file and test it touches, before building). The zips' spot files are not
        imported. The first step is one weekly zip, with time and size measured, before the rest.
     4. **P5-8:** in a bar replay the backtester refuses a strategy that sells to open, until the
        owner chooses a rule for short exits.
     5. **A feature-engine failure with an open position** (**human review**): in paper and live the
        account must go reduce-only, with a way to flatten or a protective stop that does not
        depend on features. With no open position the kill switch is enough. Cards P4-1, P5-2 and
        P5-3.
     6. Every series a strategy trades on needs at least one feature, so that `bars_since_gap`
        exists for it (card P4-1). This narrows the third point of decision 103.
105. **Review of the short-premium file and the Phase 4 cards** (owner, 2 January 2027). All
     approved.
     1. **P4-1** is approved, with `Strategy.on_resume` (default does nothing) and a read-only
        `Context.option_type(instrument_id)` (contract changes). A disabled strategy with a position
        gets the same reduce-only and flatten rule as a feature failure (per strategy or per account
        is decided in P5-2). A backtest with a disabled strategy runs to the end and is marked
        FAILED. No timers in v1. The `bars_since_gap` output is enough.
     2. **`intent_id`** is built from the strategy id, the signal bar's end, the purpose, and the
        held instrument id (exits) or the side and the whole spec (entries, as changed by
        decision 108), so that two exits, or two different entries, on one bar differ.
     3. **P4-2:** enter only on a bar with `flipped`; the expiry-day rule is in the resolver (P5-1);
        Muhurat and drill days in paper and live need a rule before P6-2; an exit time that is not
        a bar end is refused.
     4. **P4-3** is approved. The stand-in book gives each entry a deterministic made-up instrument
        id. `run_signals` also prints the date and time of each flip (times only) for a list of days
        the owner gives, so that the owner compares them with the chart. M4 needs this as well as
        the equal lists.
     5. **P5-8:** a strategy that declares it sells to open is refused at startup; the first sell
        that would open a short ends the run as FAILED, as a backstop. The new dataset value is
        `option_history`, the source tag `optionhistory`.
106. **The short-premium strategy, and selling to open** (owner, 2 January 2027). The owner's
     short-premium Supertrend strategy is **not scheduled**, to be built after M5
     (`docs/strategies/short-premium-supertrend.md`). **No Phase 4 or 5 contract may rule out
     selling to open.** The refusal of decision 104.4 is a check in the backtest runner only, to be
     removed when a rule for short exits exists; it is not part of any contract, strategy base,
     resolver, risk engine, order manager, simulated broker or portfolio.
107. **P4-1 as built** (2 January 2027), for the owner's review.
     - A plug-in is a subclass of `PluginStrategy` (`strategies/base.py`) in a module of
       `trading.strategies`, with a `type_name` and a strict `params_model`.
     - Startup also refuses a need whose instrument is not among the run's instruments. A refusal
       names the parameter and the kind of fault, never the value.
     - The composition root passes in the `option_type` lookup and the portfolio view. No
       instrument data is wired yet, so by default `option_type` raises for every instrument.
     - A strategy's portfolio view answers only for itself; asking for another strategy raises.
     - A failed feature engine silences every callback, `on_fill` and `on_stop` included.
     - After a reset no tick is delivered before `on_resume`.
     - The last 10,000 intent ids of each strategy are remembered for the reuse check.
108. **Entry ids, order tags and positions** (owner, 2 January 2027).
     1. The entry `intent_id` key is the side plus a fixed-order string of the whole spec
        (underlying, option type, expiry rule, strike rule), not the side alone. No random number,
        no clock, no object address. Two entries with an identical spec and side on one bar are a
        true duplicate and are still refused. As built, the spec's `kind` is in the string too.
     2. The `intent_id` is not the broker's order tag. The tag is derived from it (short, and
        within what the broker allows, which the adapter notes must confirm first), and the
        mapping is kept. The broker's limit is not to be guessed (card P5-3).
     3. After a feature failure a strategy's `on_fill` is silent, so the risk engine and order
        manager use the portfolio's positions, never anything a strategy remembers (card P5-2).
109. **P4-2 as built** (2 January 2027), for the owner's review.
     - The strategy type is `supertrend` (`strategies/supertrend/`). It keeps no state.
     - A parameter the card did not have: `underlying` (`NIFTY`), the name the options of
       `instrument` use. The link is data (`config/zerodha-index-links.yaml`), which a strategy
       does not read, and nothing is worked out from the id.
     - That `instrument` is an index cannot be checked without instrument data: only the
       `EXCHANGE:SYMBOL` form is, and the run must include it.
     - "A bar end of the timeframe" is counted from the 09:15 open, with 15:30 also one. The hours
       are constants of the strategy.
     - An exit asks for the configured `lots`, not "the held lots": a position counts units and a
       strategy has no lot size. They differ only if fewer lots than configured are held (a partial
       fill, with `lots` above 1), and then the order manager must refuse or reduce the exit
       (card P5-3). Giving strategies the held lots would be a contract change.
     - While a position stays held, an exit is asked again on every later bar, each with its own
       intent id. The order manager must not send past flat (decision 27).
     - The example config holds the strategy commented out: it needs stored history of NIFTY50.
110. **P4-3 as built** (2 January 2027), for the owner's review.
     - `python -m trading.tools.run_signals --config FILE [--from] [--to] [--flips DATE ...]`. The
       config holds exactly one `supertrend` strategy. Only its strategy, storage, calendar, hub and
       feature settings are used: the run is always a backtest with no credentials, whatever mode
       the file names (only `app/` may check the mode).
     - Replayed: every stored day in the range with a regular NSE session. Muhurat and drill days,
       and days the calendar does not cover, are left out and counted.
     - The separate calculation builds its own bars from the 1m bars and starts on the same bars as
       the engine's warm-up: the last max(`features.warmup_bars`, 5p) before the first day, or all
       there are. A Supertrend depends on where it started (card P3-4).
     - The stand-in book fills each intent at once and whole, under ids `SIM:<underlying>-<CE|PE>-<n>`
       counted in order. **Needs human review:** it hides rejects, partial fills and delays, so an
       equal run says nothing about those (P5).
     - The printed flip times are the separate calculation's. Flips are not themselves compared: the
       exit code rests on the two signal lists.
     - The order of the signals of one time is compared too: an exit comes before the entry of the
       same bar, in both lists and in the written file. The same signals in another order are a
       difference (owner's review, 2 January 2027).
     - The signals are written to `data/signals/signals.csv`, replacing the last run's.
111. **Supertrend checked against the owner's chart** (owner, 2 January 2027; the owner's message
     numbers it 109, which was already taken).
     - Supertrend(10,3) on 5m NIFTY was checked against the owner's chart on 10, 14, 28 and 30
       December 2026.
     - The architect's independent calculation (Wilder ATR seeded with the mean of the first 10
       true ranges, the close compared with the same bar's final band, stored Zerodha 1m bars built
       into 5m bars) gave the flips the owner's chart shows, within the labelling of the candle.
     - A simple-average ATR fit worse.
     - How the chart seeds its ATR and which band it compares is therefore **verified on those four
       days**, and on no others.
     - M4 still needs `run_signals` to match the separate calculation over the stored history.
112. **Exits larger than the holding, and the option type lookup** (owner, 2 January 2027; the
     owner's message calls it 111, which was already taken).
     - An exit larger than the held quantity minus the working exit quantity is **clipped** to it,
       not rejected (card P5-3; design spec 5.10 and 5.11). **Human review** when built.
     - Every path that runs a strategy (backtest, paper, live) supplies the `option_type` lookup,
       including for synthesised option-history records (card P5-5). Without it a strategy that
       holds anything is disabled.
113. **Phase 5 open points** (owner, 2 January 2027). The Phase 5 cards (61da488, 3e4624d,
     20e55e0, d19db6c) are approved as drafts.
     1. **Bars of a contract chosen during the day:** a subscription takes effect at once; only
        bars ending after it are delivered. Tests: no bar ending at or before the subscription time
        is delivered; two runs are equal (card P5-8).
     2. **Order tag:** at most 20 characters, uppercase letters and digits only, derived from the
        `intent_id` by a hash; the children of a slice get a tag from the `intent_id` and an index;
        the mapping is kept and survives a restart. The same rule in backtest and live; the
        simulated broker rejects a longer or non-alphanumeric tag. The source is Zerodha staff
        replies on the Kite forum, **not the official docs** (adapter notes).
        - Also in the adapter notes: a forum reply says market orders need market protection (0 is
          rejected, omitting it applies no default). `OrderIntent` has no such field; the live
          adapter (P6) must decide it. **Not verified against the current docs.**
     3. **Candidate strikes in a bar replay** come from a provider passed to the resolver's
        constructor, defined in `execution/resolver.py`. No change to `core/interfaces.py`.
     4. **Spot link:** a config map `spot_instruments`, for example `NIFTY: NSE:NIFTY50`. An
        underlying with no entry is refused at startup.
     5. **Cost rates, slippage and margin are not guessed.** The architect researches the cost
        table, with dates and sources; P5-4 waits for it. Slippage is run as a grid of values, and
        all are reported.
     6. Per card:
        - **P5-1:** a tie goes to the lower strike. Days to expiry are calendar days; the example
          value is 0 (second case 1). The spot age limit is 120 seconds in the example config for
          a bar replay.
        - **P5-5:** average cost. `day_pnl` is realised plus the unrealised change since the day's
          first mark, net of fees. A leftover position is possible and is flagged.
        - **P5-2:** for v1 (long only), flatten at once on a feature failure with a position; a
          disabled strategy's own positions are flattened; a feature-engine failure covers the
          whole account.
        - **P5-3:** a clipped exit that is not whole lots sends the units held (**unverified** with
          the broker; the safety net alerts on a reject).
     7. P5-7 step 1 (one weekly zip, time and size measured) is built right after P5-1, and the M5
        import is the 2024 expiries only.
114. **Fills, exits and the report** (owner, 2 January 2027). P5-1 (532766f) and P5-5 (a91c305)
     are approved.
     1. **Fill scope:** a backtest scopes its stored fills to the `run_id`, so each run starts with
        an empty portfolio; paper and live scope by mode, so a position survives overnight. A
        restart within one backtest `run_id` restores that run's fills (card P5-5).
     2. **A `ResolutionReject` for an exit** raises a critical alert (a position is left
        unmanaged), and the next bar's exit is resolved again; the safety net is the backstop
        (cards P5-2, P5-3).
     3. **Settlement at expiry** may be at price 0, which the book refuses for a fill. It has its
        own path: a settle step, not a fill, decided on card P5-4 before building.
     4. **An entry has a maximum wait for a fill** (config, proposed 2 minutes); beyond it the
        order is cancelled and counted as a skipped entry. The value is chosen at P5-8 (cards
        P5-4, P5-8).
     5. **The report counts the entries where the ATM strike chosen was not the nearest listed
        strike**, with the distance. The resolver reports it with a counter; no contract change
        (cards P5-6, P5-8).

115. **Costs, settlement, slippage and the M5 lot** (owner, 2 January 2027). 4ac5f42 (fill
     scope), the settle-step design and bf2a685 (with the lot size fix) are approved.
     1. **The cost table** (`docs/cost-table-nifty-options.md`, by the architect) is the source of
        the P5-4 cost file, `config/costs.yaml`: one row per date, each with its from-date and
        source, rates as strings, and a refusal for a date before the first row. Rows from
        2026-03-01 are verified against two contract notes; earlier rows are from circulars only
        and stay labelled unverified in the file.
     2. **Settlement** at expiry is a settle step, not a fill, and may be at price 0. An option
        bought and exercised pays STT on its intrinsic value (0.125% to 2026-03-31, 0.15% from
        2026-04-01), and the brokerage applies. The settle value comes from the stored spot, an
        approximation of the exchange's closing value; the report says so.
     3. **Slippage** is run as a grid (0.5, 1 and 2 index points per side) and all are reported.
        The values are assumptions, labelled.
     4. **Rounding** follows the contract notes: STT and stamp duty to whole rupees, the other
        lines to paise.
     5. **M5 lot:** a backtest trades a fixed 65 units a lot for every expiry, labelled a research
        assumption, unless the owner decides otherwise.

116. **Slippage is in premium points** (owner, 2 January 2027). This corrects the unit in
     decision 115 item 3, which said index points: slippage is in points of the option's price
     (premium points), not of the index. The values stay 0.5, 1 and 2 per side.

     With the approval of P5-2 as a draft, the owner also answered its open points:
     1. **A feed or broker fault** blocks new entries at once, with a critical alert. It does not
        flatten: the hard-time safety net (P5-3) does.
     2. **The kill switch is cleared** by the operator with `tools/clear_kill_switch.py --by NAME
        --reason TEXT`, with the run stopped. It prints the record and asks for a typed
        confirmation.
     3. **Limit values:** a backtest or paper run uses loose placeholder values, labelled as such.
        The live values are the owner's to set later.
     4. **`daily_loss_action`** (`lockout_day` or `kill_switch`) is required with a daily loss
        limit. The backtest config uses `lockout_day` (card P5-2).

117. **P5-3 accepted, and what live needs** (owner, 2 January 2027). The choices made in P5-3
     (21d8eb9) are accepted, and it is approved as a draft. The requirements below are for paper
     and live. None is built now; they are on cards P6-1 and P7-2.
     - a. A send that fails is sent again only after an error that proves the order never reached
       the broker. After a timeout or an unknown result: wait, read the order book, reconcile,
       and never send again blindly. A flatten sent twice in error opens a short. A repeated tag
       is not assumed to stop a duplicate at the broker.
     - b. An illegal change of order state (for example CANCELLED then FILLED) in live and paper:
       a critical alert, the stored state is kept, a reconcile is started, and the run does not
       stop. A backtest still raises.
     - c. Positions with no `strategy_id` are flattened by a kill and by the safety net;
       reconciliation attributes them to a strategy or flags them.
     - d. A notifier that reaches the owner is a blocker for paper and live.
     - e. A FAILED run with positions open: flatten before stopping, or alert loudly. Which, is
       decided on the P6 card.
     - f. Half-day and Muhurat sessions get their own safety time.
     - g. A cancel goes to the order's own broker (the router's `broker_for`), not to the single
       broker, before a second broker exists.

## Open decisions

- Second broker (deferred; blocks P1-7).
- Hosting for the recorder: local machine or a small always-on VM.
- Whether the permanent recorded layer keeps ticks, 1-minute bars or both (suggested: both at first).
- Live risk budget: maximum daily loss and lot cap.
- Team size and weekly time available.
- Zerodha's written answer on terms 2a, 4b and 2e (decision 51; blocks nothing).

## Compliance checks to do before going live

- Read each broker's terms on automated login. Storing market data: see decision 51.
- Check current exchange and broker requirements for API and algorithmic trading (for example static IP registration or strategy registration). Not verified in this project.

## Data audit checklist (for the existing 2021 to 2026 option data)

- File format and layout (CSV or Parquet; per day, contract or expiry).
- Columns: OHLC, volume, OI, bid/ask.
- Timestamp convention (bar start or end) and timezone.
- Price units (rupees or paise) and volume units (lots or units).
- Expired contracts included; strike coverage; expiry coverage (weekly and monthly).
- Symbol format and mapping to canonical IDs.
- Missing days, special sessions, pre-open rows.
- No lot size history is needed: historical backtests use the fixed policy (decision 43).
- Put-call parity check against spot at the same minute, and a one-minute shift test.
