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

- The owner already holds 1-minute NIFTY option data for 2021 to 2026. Its format, columns, timestamp convention, units and coverage have NOT been audited yet. Audit first (see "Data audit checklist" below).
- NIFTY spot and India VIX 1-minute history will be fetched from the broker's historical API and stored. For Zerodha, per public forum posts, minute data is limited to 60 days per request and 3 requests per second. Confirm the plan includes the historical API, and test a short range first. Keep raw responses, then normalise.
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

## Open decisions (needed before phase 1)

- First broker and second broker.
- Source and period of historical NIFTY spot data (broker history API planned).
- Hosting for the recorder: local machine or a small always-on VM.
- SQLite or Postgres (suggested: SQLite first).
- Whether the permanent recorded layer keeps ticks, 1-minute bars or both (suggested: both at first).
- Live risk budget: maximum daily loss and lot cap.
- Team size and weekly time available.

## Compliance checks to do before going live

- Read each broker's terms on automated login and on storing market data.
- Check current exchange and broker requirements for API and algorithmic trading (for example static IP registration or strategy registration). Not verified in this project.

## Data audit checklist (for the existing 2021 to 2026 option data)

- File format and layout (CSV or Parquet; per day, contract or expiry).
- Columns: OHLC, volume, OI, bid/ask.
- Timestamp convention (bar start or end) and timezone.
- Price units (rupees or paise) and volume units (lots or units).
- Expired contracts included; strike coverage; expiry coverage (weekly and monthly).
- Symbol format and mapping to canonical IDs.
- Missing days, special sessions, pre-open rows.
- Lot size history source (exchange circulars).
- Put-call parity check against spot at the same minute, and a one-minute shift test.
