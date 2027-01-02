# Automated Trading System: Core Engine Design Specification

Version 0.1 (draft) | 20 December 2026 | Scope: core engine, pluggable strategy interface, Supertrend base strategy

## 1. Purpose and scope

This is the build specification for the core engine of a modular automated trading system. For each module it states the function, interfaces, dependencies and implementation approach. Strategies are plug-ins. Version 1 ships one strategy, Supertrend, as the reference implementation.

**Goals**

- One engine, three modes: backtest, paper, live. Strategy, feature, risk and order logic are identical in all modes. Only the data source, broker adapter and clock change.
- Market data from multiple brokers with automatic failover.
- Order placement through multiple brokers behind one interface.
- Declarative, shared feature engineering with correct warmup.
- Strategies added by dropping in a file and a config entry, with no engine changes.
- The same reporting in every mode, plus a recorder profile that builds the option dataset backtests need.

**Non-goals for v1**

- Greeks/IV analytics and a strategy selector (extension points are in section 14).
- Low-latency or co-located execution.
- Portfolio optimisation, ML pipelines, a full web UI.
- Asset classes beyond NSE cash, index and F&O.

**Initial focus:** NIFTY index (spot or futures) for signals, and NIFTY weekly options as the traded instrument. Equities use the same model.

## 2. Requirements

| ID | Functional requirement |
| --- | --- |
| FR1 | Run backtest, paper and live from the same code, selected by one mode setting. |
| FR2 | Ingest ticks from at least two brokers, serve one de-duplicated stream, fail over automatically. |
| FR3 | Map every instrument to one canonical internal ID. Broker symbols exist only inside adapters. |
| FR4 | Build bars from ticks with one builder used by live and replay. |
| FR5 | Compute declared features once, share them, and enforce warmup before a strategy receives data. |
| FR6 | Strategies declare needs and emit order intents. They never call a broker. |
| FR7 | Resolve symbolic contracts (for example ATM weekly CE) to a canonical contract once per intent. |
| FR8 | Pre-trade risk checks and a kill switch. |
| FR9 | Route orders to a chosen broker idempotently, with a tracked order state machine. |
| FR10 | Track positions and PnL per strategy and in total. Reconcile with the broker in live mode. |
| FR11 | Persist raw ticks, bars, orders and fills. Compact to Parquet after market close. |
| FR12 | Produce reports: equity curve, drawdown, trade log, daily PnL, slippage. |
| FR13 | Authenticate each broker daily, keep sessions valid, expose their health, and keep credentials out of logs, data and non-live modes. |

**Non-functional requirements**

- Determinism: the same data and config give the same backtest result.
- Durability: a mid-day restart restores state from the journal.
- Safety: live mode needs explicit confirmation. Paper and backtest cannot load live credentials.
- Observability: structured logs, metrics, and alerts on feed switch, order reject and kill switch.
- Testability: every module runs with fakes. Golden replay tests exist for the pipeline.
- Performance: single process. Tick-to-intent latency target is tens of milliseconds, to be measured rather than guaranteed.

## 3. Architecture overview

```
Data sources -> Feed + failover -> Market data hub -> Feature engine -> Strategies
   -> Contract resolver -> Risk engine -> Order manager -> Broker adapters
                                              |                  |
                                      Portfolio + PnL <--- fills +

Shared services: Instrument master, Calendar, Clock, Config
Records: Storage, Reporting
```

**3.1 Design principles**

1. The edges change, the core does not. Data source, broker adapter and clock are the only mode-specific parts.
2. Strategies never touch brokers or raw feeds.
3. One single-threaded, deterministic event loop. Slow work goes to separate tasks or processes.
4. Canonical instrument IDs everywhere inside the core.
5. Nothing calls the system time. Everything asks the Clock.
6. Resolve a contract once. Retries, modifies and cancels reuse the resolved ID.
7. Dependencies point one way: strategy depends on engine depends on hub depends on feed, never the reverse.

**3.2 Modes**

| Slot | Backtest | Paper | Live |
| --- | --- | --- | --- |
| Data source | Replay of stored data | Live feeds with failover | Live feeds with failover |
| Broker adapter | Simulated broker | Simulated broker | Real broker adapters |
| Clock | Simulated, driven by data | Real | Real |
| Instrument master | As of the simulated date | Today | Today |
| Storage namespace | backtest/run\_id | paper/ | live/ |
| Reconciliation | Off | Off | On |

**Record profile.** A fourth run profile, record, uses the live feed and the hub with no strategies, risk or order manager, and writes the journal and compacted Parquet that later backtests replay (section 5.17).

## 4. Cross-cutting conventions

**4.1 Events.** All modules communicate through typed, immutable events on an in-process bus.

| Event | Key fields |
| --- | --- |
| TickEvent | instrument\_id, price, volume\_delta, bid, ask, exchange\_ts, recv\_ts, source |
| BarEvent | instrument\_id, timeframe, open, high, low, close, volume, start\_ts, end\_ts, source |
| FeatureEvent | bar, values (feature key to value), ready flag |
| OrderIntent | intent\_id, strategy\_id, spec (symbolic) or instrument\_id, side, lots, order\_type, limit\_price |
| ResolvedOrder | intent, instrument\_id, qty, spot\_at\_resolution, resolved\_at |
| OrderUpdate / FillEvent | order\_id, intent\_id, status, filled\_qty, price, fees, ts |
| FeedSwitched, RiskReject, KillSwitch, SystemAlert | operational events |

**4.2 Time.** Exchange timezone is Asia/Kolkata. Storage uses UTC nanoseconds. Every event carries the exchange timestamp. Bars close on exchange time, never on arrival time.

**4.3 Identifiers.** Canonical IDs are built from structured fields, for example NSE:NIFTY50 for the index and NFO:NIFTY:OPT:2026-12-29:26000:CE for an option. Strikes are Decimal or scaled integers, never floats.

**4.4 Numbers.** Prices and money use Decimal. Quantity is stored in units, with lots derived from lot size valid on the date.

**4.5 Bus and concurrency.** An asyncio event loop with one global FIFO queue, drained by a single dispatch loop. Handlers are synchronous and must be fast. publish() only queues; the engine calls dispatch\_pending(). An event published inside a handler is delivered after the current event finishes, never re-entrantly. Subscribing to a type also receives its subclasses, and handlers for one event run in subscription order.

- **Non-critical handler failure:** logged; the other handlers still run. Disabling a failed strategy is the job of the strategy wrapper, not the bus.
- **Critical handler failure** (subscribed with critical=True: risk, portfolio, order manager, journal): logged at CRITICAL, a SystemAlert(CRITICAL) carrying the failed event's ts is published, and the fault callback set by the composition root is called. The other critical handlers still run.
- **Faulted state (fail-safe):** after a critical failure, or a fault callback that raises, the bus delivers only to critical subscribers. A full queue and a failing critical timer count as critical failures. Non-critical subscribers receive nothing, including events already queued and the bus's own alert; these are held in order. reset\_fault(source) clears one source, and the bus resumes only when every faulted source is reset. A non-critical failure alone does not change delivery.
- **Held backlog:** bounded by the maximum queue depth. Everything queued at the time of the fault is kept. If the backlog fills, newer events are not delivered to non-critical subscribers; this is logged at CRITICAL and counted. Critical subscribers are unaffected.
- **Who is critical:** a handler is critical if the system cannot get flat safely, or cannot tell the owner what happened, without it. Critical: kill switch and risk, order manager, broker adapters, portfolio, journal and recorder, alert sender. Non-critical: strategies, features, entry resolver, reporting. The market data hub is critical (decision 59). The composition root states critical on every subscription.
- **Response to a fault:** the fault callback alerts the owner directly (log and notifier), not only through the bus. In backtest and paper a critical fault ends the run as FAILED. In live, reset\_fault is called only for an explicit operator action.
- **One alert per handler:** later failures raise no new alert until the fault callback's owner resets the handler, but each is still logged and calls the callback. A failure while handling the bus's own alert publishes no further alert.
- **Queue depth:** the queue has a configurable maximum. A publish beyond it is a fault: it is reported like a critical failure and publish() raises, so no event is lost silently. Publications made while a fault is being reported are accepted above the limit.

**4.6 Configuration.** YAML validated by pydantic models. One file per run plus one per strategy; until the strategy loader exists, strategy entries are inline in the run file. core/config.py is a pure schema: unknown fields are rejected, errors never echo input values, and a field whose name ends in api\_key, token, password or secret is rejected at any depth. Run files live in config/. `features.warmup_bars` (default 500, decision 86) is the least number of bars a feature is warmed with.

Secrets come from environment variables or a secrets store, never from config files: a config names a credential set (data\_credentials on the feed, trading\_credentials on the order broker). SecretsProvider.get(name) returns a value or raises SecretNotFound.

**Profile guards** (app/profiles.py): live needs an explicit confirm flag given outside the file, and an order broker that is present and is not the simulated one. Backtest and paper allow only the simulated broker and no trading credentials. Record allows no strategies and no order broker. Only backtest allows a lot size policy (lot\_size\_policy: policy fixed, with a whole number above zero per underlying); record, paper and live refuse it, and without it lot sizes come from instrument data. The storage folder is derived from the profile (root/backtest/run\_id, root/paper, root/live, root/record) and cannot be configured, and the root may not contain '..' or a folder named after a profile.

**4.7 Logging.** One JSON object per line with run\_id and mode. Never log per tick or per bar; log events only. Exceptions are logged by type and stack frames; only a SafeMessageError has its message written, after redaction. Live and record runs also write the log to a file in the run's storage folder.

## 5. Module specifications

### 5.1 Composition root and configuration

**Purpose:** build the whole system from config and wire dependencies. The only place that knows the mode. **Location:** src/trading/app/engine.py, outside core, so that core imports no other module. The profile guards are in src/trading/app/profiles.py; the configuration schema in core does not check the mode. **Responsibilities:** validate config, instantiate clock, feed, broker and every module for the selected profile (backtest, paper, live or record), refuse to start in live mode without the confirm flag, apply the mode’s storage namespace. **Interface:** build\_engine(config) returns an Engine with start(), stop() and kill(). **Depends on:** every module it wires. **Used by:** the command-line entry point. **Implementation:** a factory function with one branch per mode. No other module may test the mode. A code review rule and a lint check enforce this.

### 5.2 Clock and calendar

**Purpose:** a single source of time and market sessions. **Responsibilities:** now(); schedule timers (square-off time, bar close timers); session open and close; holidays; weekly and monthly expiry dates; previous and next trading day. **Interface:** Clock.now(), Clock.call\_at(ts, fn, \*, critical=False), which returns a TimerHandle with cancel(). A failing critical timer (square-off, risk) publishes SystemAlert(CRITICAL) and calls the same fault callback as the event bus. Calendar.is\_open(exchange, ts), Calendar.next\_expiry(underlying, rule, ts), Calendar.trading\_days(exchange, a, b), Calendar.session(exchange, day), which returns a TradingSession (exchange, day, open, close, kind, pause) or None, and Calendar.previous\_trading\_day and next\_trading\_day(exchange, day), strictly before and after. **Special sessions (decision 77):** kind is regular, muhurat or dr_drill; a normal day is regular. A session may have one pause, and then trades in two windows (TradingSession.windows, window_at(ts)): the pause is not open, takes no ticks, ends the bars before it, and the bars after it align to the second window’s open. **Implementations:** RealClock (the only code that reads system time; returns Asia/Kolkata time) and SimClock (advances only through advance\_to(ts), called by the replay feed, never backwards). **Timer rules:** timers fire by due time, then registration order. A past time fires on the next dispatch, never inside call\_at; for SimClock that is the next advance\_to. During a SimClock callback now() is the due time. A failing timer is logged and does not stop later timers. For a critical timer the alert carries the due time, and there is one alert per callback name until reset. Both clocks take a faulted() callable; while it returns True, non-critical timers are dropped with a CRITICAL log and critical timers still fire. A dropped timer is not run after a reset. If one timer stops the run of a batch, the timers not yet run stay scheduled. A failing failure reporter is logged and does not stop later timers; the clock then sets reporter\_failed (a read-only property), drops non-critical timers from then on and calls on\_reporter\_failed (a constructor argument) once, which the engine uses to stop immediately. **Periodic timers:** infrastructure timers (bar close, session open and close, square-off) are critical. Strategy timers are non-critical. SimClock.next\_due() (not on the interface) gives the time the next timer will fire, for the replay driver. RealClock re-checks the wall clock at least every second. **Depends on:** config, holiday and expiry data. **Used by:** almost every module. **Implementation:** calendar data loaded from versioned files and refreshed from official exchange circulars. Expiry rules are data, not hardcoded, because they have changed before. Holidays and expiry rules are kept per exchange (NSE and BSE), and an expiry that falls on a trading holiday moves to the previous trading day.

**Calendar data and rules:** FileCalendar loads versioned YAML files, one of sessions per exchange and one of expiry rules per underlying (format in config/calendars/README.md). The underlying to exchange mapping comes from the rule files. A date, exchange or underlying that is not covered raises CalendarError; it is never read as having no holidays. FAKE files are refused unless a test asks for them. is\_open includes the open and excludes the close. next\_expiry returns today on an expiry day until that session closes. monthly\_next\_distinct is the next monthly expiry not given by weekly\_nearest or weekly\_next. An explicit date that is not an upcoming expiry raises. A file may carry provenance (status, prepared, sources, notes), which changes no calculation and is reported as FileCalendar.provenance.

### 5.3 Instrument master

**Purpose:** canonical instruments and their mapping to each broker. **Responsibilities:** daily download of each broker’s instrument dump before market open; normalise to structured fields; cross-match on ISIN for equities and on (underlying, expiry, strike, type) for derivatives; version lot size, tick size and validity dates; keep expired contracts forever; archive a chain snapshot (strikes, lot size, tick size, expiries) every day; cover NSE (NFO) and BSE (BFO) derivatives; expose chain queries. **Interface:** to\_broker(id, broker), from\_broker(broker, token or symbol, as\_of), which returns an InstrumentId or None, lot\_size(id, date), tick\_size(id, date), chain.expiries(underlying, date), chain.strikes(underlying, expiry, date), chain.contract(underlying, expiry, strike, type). Brokers reuse tokens, so from\_broker takes the date the token was seen. chain.expiries gives option expiries only, so each has strikes; a futures-only expiry is not among them. to\_broker gives the mapping in the latest version of the contract. An index has no lot or tick size, so lot\_size and tick\_size raise InstrumentError for one. A question that cannot be answered raises InstrumentError; there is no default, and a match with two instruments is refused. **Depends on:** storage, broker dump downloads. **Used by:** feed adapters, hub, resolver, adapters, importer. **Implementation:** tables instrument and broker\_instrument in a relational store, loaded into in-memory dictionaries at startup. Sanity checks (counts, lot sizes agree across brokers, expiries are trading days). The system refuses to start if the refresh fails or mappings for the standby broker are missing for subscribed instruments. A failed refresh saves no snapshot, so this is checked by the snapshot's date: on a trading day, paper, record and live refuse to start unless the latest snapshot was taken that day at or after 08:30 IST (decision 57; app/profiles.py). The standby broker check is not built.

**Reference database:** InstrumentStore (core/interfaces.py), implemented in src/trading/storage/sqlite.py. save(records, taken\_at) takes everything the dump lists on that day and returns a snapshot id; load(snapshot\_id, underlyings) returns the records of that snapshot (None: the latest) whose underlying is listed. Every record sets underlying, also equities and indices. One InstrumentRecord (core/models.py) is one instrument for one validity period, with one BrokerInstrument per broker. Every record given to save has valid\_from equal to the date of taken\_at in Asia/Kolkata and valid\_to None; the store works out validity and refuses anything else, an empty list, a repeated instrument\_id and a taken\_at that is not later than the latest snapshot's. A record with synthesised set is made up for research from underlying, expiry, strike and side, for a contract that no dump lists (card P5-7): it has no broker mapping, so to_broker refuses it, and the store refuses to save it.

**Snapshots and validity:** each version is stored once and never edited. A change, including a change of valid\_to, stores a new version and marks the old one as replaced from that snapshot on. A snapshot is the set of versions known when it was taken, so a later save never changes what an earlier id returns. A changed value ends the old period the day before and starts a new one; a second save on the same day replaces that day's version. An expired contract (gone from the dump after its expiry date) has valid\_to equal to its expiry date. A contract that disappears while not expired, or a cash instrument, has the date of the last save that listed it. One that comes back starts a new period. Nothing is deleted. The schema carries a version number and an unknown one is refused; a save is one transaction. An instrument has at most one open version, enforced by a unique index. The writer uses write-ahead logging, so a reader during a write sees the last committed snapshot; a connection that cannot get its lock within the busy timeout raises StorageError.

### 5.4 Feed layer

**Purpose:** get normalised ticks from brokers and present one stream. **Components:** FeedAdapter per broker, FailoverManager, ReplayFeed for backtest. **Adapter responsibilities:** connect through the MarketDataTransport (core/interfaces.py) that the composition root passes in, subscribe by broker token, parse, convert to TickEvent with the canonical ID, expose health (connected, last message time, lag). The transport takes the session from the broker session manager (section 5.18) and the data key from the secrets provider and adds them itself, so a feed adapter never holds either. **Failover responsibilities:** keep the standby connected and subscribed; choose the active feed from health signals (connection, heartbeat, staleness of liquid canary instruments, latency); apply hysteresis before switching back; dedupe by instrument, exchange timestamp and cumulative volume; recompute volume deltas against the new feed’s baseline on switch; trigger gap-fill from the new broker’s historical API; emit FeedSwitched; journal raw ticks from both feeds. **Interface:** subscribe(instruments), events() as an async iterator, health(). **Depends on:** instrument master, clock, config. **Used by:** the hub. **A subscription made during a replayed day** takes effect at once, and only bars ending after it are delivered (decision 113, card P5-8; not built yet). **ReplayFeed** (card P2-5): reads a stored day through MarketDataStore and moves SimClock to each event’s arrival, running the timers due first; the clock never goes backwards. Recorded ticks replay in the order they were stored and arrive at their recv\_ts, so late ticks and timer closes happen as they did live. Stored history has no arrival time: a 1m bar arrives at its end, bars of one instant by instrument id, and the hub takes them as input (on\_bar). An empty or missing day is an error. Health is always connected and subscriptions filter what is delivered; an instrument subscribed while a day is being read is delivered from the next day. **Notes:** staleness checks must use liquid canaries because illiquid options may not tick for minutes. Respect each broker’s WebSocket instrument cap by prioritising open positions, then ATM-near strikes. Subscriptions can change during the session (strikes are added as spot moves), span several segments (NFO and BFO), and are split across sockets when a connection cap is reached. The standby broker receives the same set, and a startup check confirms that it can serve every subscribed segment.

### 5.5 Market data hub

**Purpose:** the single source of market data during the session. It ingests, holds and serves. It does not trade or compute indicators. **Responsibilities:** maintain the subscription registry (union of all needs plus the option window plan from the subscription planner, pushed to the feed layer); hold latest tick, a bounded tick ring buffer and in-progress bars; build bars at requested timeframes (1m from ticks, higher from 1m, aligned to 09:15 boundaries, with open interest and last bid/ask carried on option bars); close a bar on the first tick at or after the boundary or on a timer, which waits a grace period (a config value, set from measured lag) after the boundary; never change or republish a closed bar: a late tick is journaled and counted but left out of bars; publish BarEvent, whose ts is the end of the bar; be a critical subscriber (decision 59); append raw ticks to the journal asynchronously; replay the journal on restart through the same code path; serve history of closed bars. **Interface:** register\_need(instrument, timeframe), latest(id), recent(id, n), bars(id, timeframe, n), plus BarEvent publication. **Depends on:** feed layer, clock, calendar, instrument master, storage. **Used by:** feature engine, resolver, risk, portfolio, simulated broker, reporting. **Implementation:** dictionaries keyed by canonical ID, all structures bounded. The journal writes a batch 100 ms after its first tick or at 1,000 ticks, on a clock timer, and forces it to disk. Pre-open and post-close ticks are filtered by session. Spot index bars have volume 0: strategies must not use index volume. **Bars as input (card P2-5):** the hub also takes finished 1m bars (stored history). They are published after the boundary timer like bars built from ticks, higher timeframes are built from them, and a bar for a minute already held or closed is counted and dropped. They give no latest tick, so latest and mid are empty in a bar replay. **Order and filtering (decision 70):** bars that close together are published lower timeframe first, then by instrument id. Only a tick of the clock’s day, inside its exchange’s session and with a positive price, reaches latest, recent and the bars; the others are counted. Higher timeframes are registered before the first tick or bar of history. **Stored history (card P3-4):** load_history(bars) takes the 1m bars of days before the clock’s day, oldest day first, and builds the higher timeframes from them. They are held like any closed bar, nothing is published, and it is refused after a tick, a bar or a restore. It is a method of the hub, not of MarketDataView. The grace, the buffer sizes and the quote age limit of mid are under `hub` in the run config. **Restart (decisions 60 and 71):** before any strategy starts, the day’s journal runs through the same hub code. Nothing is published or journaled again. Each tick first closes the bars the timer would have closed by its arrival. The process counts as down from (the journal’s batch wait + the bar grace) before the arrival of the last journaled tick (or from the start of the day, if there is none) until it came back; that time is kept in the journal folder, and every bar that overlaps such a time is dropped. **So after a restart a strategy sees a missing bar, and must decide what to do about it** (card P4-1; default: stay flat until N bars have re-formed). A feed outage while the process is up leaves the same kind of hole and needs the same answer (P6). A journal flush that takes over 50 ms is counted, warned of at most once a minute, and the slowest is kept. A run that finishes or is stopped writes a clean-stop marker (_stop.jsonl of the day) after its last flush; a kill, a fault or a crash leaves none. The hub gives every closed bar and its sources to an optional callback. End of day compaction writes Parquet partitioned by date and underlying, and reconciles the day’s 1m bars against the broker’s official bars.

### 5.6 Feature engine

**Purpose:** compute indicators from closed bars, once, and share results. **Responsibilities:** read strategy needs and build a de-duplicated registry keyed by (instrument, timeframe, feature, params); request timeframes from the hub; resolve feature dependencies (Supertrend needs ATR); update features on each BarEvent; publish FeatureEvent; manage warmup and readiness. Each feature name has one written form, parameters included (sma(20), ema(20), atr(10), supertrend(10,3)); a wrong name stops the start. **Feature library:** pure functions and small stateful classes with no I/O and no dependency on the hub. Each declares warmup() and requires, a property of the instance that labels the features it is built on with their parameters (supertrend(10,3) requires atr(10)); update() is given their outputs keyed by those labels. Each supports incremental update for live and vectorised computation for research. Both forms use the same decimal context and same order of operations, so both forms match exactly; a test asserts it. A bar of another series, or not newer than the last, is refused. **Warmup:** total bars needed is the maximum across subscribers. At startup the engine pulls that many closed bars from the hub, which draws on stored history, journal replay and, for gaps, broker historical data marked as backfill. Recursive indicators use a multiple of their period. Indicators carry over across days except those declared as session-reset (for example VWAP). A strategy receives data only when all of its features are ready. After a bus fault is reset in live, warmup gating re-opens: features must be ready again, with no gap in their bars, before a strategy acts (close\_gate; nothing calls it until reset\_fault has a caller). **As built (decision 103):** a feature is ready once its series has taken the larger of its own warmup() and features.warmup\_bars. At start the composition root reads the stored 1m bars of earlier regular sessions, the hub loads them and restores today’s journal, the engine warms up from hub.bars, and only then does the feed start. Muhurat and drill days are left out; a warm-up longer than hub.closed\_bars refuses the start. Every feature of a series also gives bars\_since\_gap, 0 on the first bar after a missing bar (decision 87). If a feature fails, the engine stops for the rest of the run, nothing is ready, one critical alert is raised, and the hub and journal go on; a backtest ends FAILED. Broker backfill of missing bars is not built. **Interface:** FeatureRegistry(needs); FeatureEngine.warm\_up(bars, today), on\_bar, which publishes one FeatureEvent per bar of a needed series, is\_ready(needs), close\_gate() and gate(needs, handler), a FeatureEvent subscriber that calls the handler only while everything it needs is ready (cards P3-4, P3-5). **Depends on:** hub, feature library, calendar. **Used by:** strategies. **Multi-timeframe rule:** a strategy triggers on its fastest timeframe and receives the last closed value of slower ones. Never the forming bar.

### 5.7 Strategy framework

**Purpose:** a stable plug-in contract so new strategies need no engine changes.

```python
class Strategy(ABC):
    id: str
    needs: list[Need]                 # instruments, timeframes, features
    def on_start(self, ctx): ...
    def on_bar(self, bar, features, ctx) -> list[OrderIntent]: ...
    def on_tick(self, tick, ctx) -> list[OrderIntent]: ...   # optional
    def on_fill(self, fill, ctx): ...
    def on_resume(self, ctx): ...                            # optional
    def on_stop(self, ctx): ...
```

**Context (read-only):** hub.latest, hub.bars, portfolio view for this strategy, clock, logger, strategy parameters, option\_type(instrument\_id) (CE, PE or None; an unknown instrument is an error, and ids are never parsed). No broker access, no file or network access by convention. **Registration:** strategies are discovered from a strategies package and enabled through YAML. The loader validates parameters and declared features at startup and refuses to start a strategy that asks for something unavailable. **Isolation:** each strategy has its own state and parameters. Exceptions are caught, the strategy is disabled for the rest of the run and an alert is raised; an intent with another strategy's id or a used intent\_id counts as one, and nothing returned by that call is published. A backtest runs to its end and is marked FAILED. A disabled strategy's open position gets the same reduce-only and flatten rule as a feature failure (decision 105; built in Phase 5). **Intent ids:** strategy id, signal bar end, purpose, and the held instrument\_id (exit) or the side with the whole spec in a fixed order (entry). An intent id is not the broker's order tag; the tag is derived from it (5.11). Position and PnL are attributed by strategy\_id carried in every order tag. **Timers and resume:** strategy timers are non-critical. They are dropped while the system is faulted and do not re-register by themselves after a reset. Each strategy re-arms its own timers in a resume step, which the engine calls only after warmup gating has re-opened. The resume step is on\_resume. v1 strategies have no timers. **Depends on:** feature engine, hub (read), portfolio (read), clock. **Used by:** resolver (via intents).

### 5.8 Base strategy: Supertrend

**Parameters:** instrument NSE:NIFTY50, underlying NIFTY (the name its options use; it is not derived from the instrument id), timeframe 5m, period 10, multiplier 3, lots 1, option expiry rule weekly\_nearest, strike rule ATM, trade\_both\_sides true or false, entry cutoff 14:45, strategy exit time 15:15 (a config value; proposed default), optional stop-loss percent on premium. **Algorithm:** hl2 is (high + low) / 2. ATR uses Wilder smoothing over the period. Basic upper band is hl2 plus multiplier times ATR, basic lower band is hl2 minus multiplier times ATR. Final bands ratchet: the final upper band only moves down unless the previous close was above it, and the final lower band only moves up unless the previous close was below it. Trend flips to up when the close crosses above the final upper band, and to down when the close crosses below the final lower band; the band compared is the one of the same bar. The trend starts on the first bar with an ATR: up if the close is above hl2, else down (decision 85). The first bar's true range is high minus low. **Rules:**

- Flip to up: emit intent BUY CE, ATM, weekly\_nearest, N lots.
- Flip to down: if trade\_both\_sides, emit BUY PE with the same spec. Otherwise only close any open CE.
- Opposite flip while holding: close the held contract by its instrument\_id, then follow the entry rule.
- Time rules: no entries after the cutoff. Exit all positions at the strategy exit time. This is a strategy time exit and stops while the system is faulted; the end-of-day safety net is separate (sections 5.10 and 5.11).
- Expiry day rule: if days to expiry is below a configured value, use the next expiry (configurable).
- At most one open position per side per strategy instance.
- On each closed bar, in this order: from the first bar ending at or after the exit time, exit everything held and enter nothing; else exit a held CE while the trend is down and a held PE while it is up, whether or not the bar flipped; else enter only on a bar that flipped, ending no later than the cutoff, with bars\_since\_gap at least bars\_after\_gap (2), and that side not held.
- The strategy keeps no state: what it holds is read from the portfolio on every bar. Only long positions are sold. An exit asks for the configured lots, as a position counts units and a strategy has no lot size (decision 109). The stop-loss on premium is not built, and a config that sets it is refused. **Features required:** supertrend(10,3), which requires atr(10). Warmup is about 50 five-minute bars, carried from previous sessions. **Exits use the position, not the spec.** The strategy passes the held instrument\_id so the exit never re-resolves to a different strike.

### 5.9 Contract resolver

**Purpose:** convert symbolic intents to one canonical contract, once. **Spec types:** AbsoluteStrike, AtmOffset(n) and PremiumTarget in v1. DeltaTarget is specified below and is enabled when a Greeks provider is configured. **Responsibilities:** pick the expiry via the calendar rule; read underlying spot from the hub and reject if stale beyond a threshold; find ATM as the nearest listed strike (a tie goes to the lower one); step n positions through the actual strike list, not by a fixed spacing; reject if the strike is not listed; fetch lot size as of now; produce ResolvedOrder carrying both the spec and the result; resolve all legs of a multi-leg intent from one spot snapshot. **Interface:** resolve(intent, now) returns ResolvedOrder or a rejection. **Depends on:** instrument master, hub, calendar, clock. **Used by:** risk and the order manager. **Rule:** intents that already carry an instrument\_id (exits, modifies, retries) bypass resolution: they keep the id and get only its lot size. **Decided (decision 113):** the spot of an underlying is the instrument named by the config map spot\_instruments, and an underlying with no entry is refused at startup; the candidate strikes come from a provider passed to the resolver's constructor (defined in execution/resolver.py); days to expiry are calendar days.

**Strike rules.** PremiumTarget and DeltaTarget scan the listed strikes of the chosen expiry and pick the closest match to the target.

- PremiumTarget(value) matches on option mid price (the bid/ask midpoint, never the last traded price) and needs only quotes from the hub.
- DeltaTarget(value) matches on absolute delta, so one rule serves both CE and PE, and needs a Greeks provider.
- Candidates come only from the subscribed option window. A strike with no fresh quote is skipped. If the best match is farther than the configured tolerance (for example a 0.30 delta target that can only be matched at 0.45), the intent is rejected.
- The ResolvedOrder stores the target and the matched value. Exits use the held instrument\_id, as before.

The resolver depends on two small interfaces rather than on the hub or a Greeks module directly:

```python
class QuoteSource:        # implemented by the hub
    def mid(self, instrument_id) -> Decimal | None: ...

class GreeksProvider:     # implemented by a future Greeks module
    def delta(self, instrument_id) -> Decimal | None: ...
```

A strategy that uses DeltaTarget with no GreeksProvider configured is refused at startup. Backtesting either rule needs recorded option quotes (section 5.17) and, for delta, a way to compute historical delta from them.

### 5.10 Risk engine

**Purpose:** the last gate before an order leaves the system. **Checks:** max order size and freeze-quantity slicing; per-strategy and global position limits; max daily loss per strategy and global; margin availability; price band and quote sanity (no quote or very wide spread means reject or convert to limit); order rate limits; duplicate intent\_id; trading window; mode guards. **v1, long only (decision 113):** a feature-engine failure with a position flattens the whole account at once; a disabled strategy's own positions are flattened. **Kill switch:** triggered by the operator, by max loss, or by a feed or broker fault. Effect: block new orders, cancel open orders, optionally flatten positions. Persists across restarts until cleared by the operator. **Faulted or kill-switched (human review):** any order that does not reduce exposure is rejected; only cancels and flatten orders pass. This includes orders queued before the fault. **Flatten path (human review):** the code that turns a kill-switch flatten request into orders is critical and uses the held instrument ids, never the entry resolver. **End-of-day square-off (human review):** a system safety net, not strategy logic. A critical square-off timer owned by the risk/OMS side builds the exit orders itself from held instrument ids on the flatten path, never through a strategy or the entry resolver. Strategy time exits stay with the strategy and stop while faulted. For each held instrument it sends only the held quantity minus the quantity in working exit orders. An exit order still working at safety-net time is stale: the safety net cancels it and flattens the remainder. Until the broker confirms the cancel, that quantity still counts as working, because the old order can still fill. If the cancel is not confirmed, the owner is alerted. The strategy exit time (proposed default 15:15) and the safety-net time (proposed default 15:20) are config values, not constants. Neither has been checked against the broker's own auto-square-off time.

**Reduce-only exits (human review):** every exit order is reduce-only. The order manager rejects any order that would take a position past flat, counting the quantity already in working exit orders. An exit for more than the held quantity minus the working exit quantity is clipped to it, not rejected (decision 112). **Interface:** check(resolved\_order) returns Approved(order, sliced) or Rejected(reason). Rejections emit RiskReject and are logged with the reason. **Depends on:** portfolio, hub, instrument master, config. **Used by:** the order manager.

### 5.11 Order manager (OMS) and router

**Purpose:** own the order lifecycle and choose the broker. **State machine:** NEW, SUBMITTED, PARTIAL, FILLED, CANCELLED, REJECTED, with legal transitions enforced. **Responsibilities:** assign client tags for idempotency: at most 20 characters, uppercase letters and digits, a hash of the intent\_id (a child of a slice: the intent\_id and an index), with the mapping kept across a restart, the same in backtest and live (decision 113; the limit is from the broker's forum, not its docs); send the units held when a clipped exit is not a whole number of lots (unverified with the broker; the safety net alerts on a reject); choose the broker by routing policy (fixed per strategy, or primary with fallback); validate the contract is mapped and tradable on the chosen broker before sending; slice above freeze quantity into child orders; retry only after confirming through the order book that the first attempt did not execute; process order updates and fills and forward them; persist every transition. **Faulted or kill-switched (human review):** before sending, reject any order that does not reduce exposure; only cancels and flatten orders pass, including for orders approved or queued before the fault. **Flatten path (human review):** the code that turns a kill-switch flatten request into orders is critical and uses the held instrument ids, never the entry resolver. **End-of-day square-off (human review):** a system safety net, not strategy logic. A critical square-off timer owned by the risk/OMS side builds the exit orders itself from held instrument ids on the flatten path, never through a strategy or the entry resolver. Strategy time exits stay with the strategy and stop while faulted. For each held instrument it sends only the held quantity minus the quantity in working exit orders. An exit order still working at safety-net time is stale: the safety net cancels it and flattens the remainder. Until the broker confirms the cancel, that quantity still counts as working, because the old order can still fill. If the cancel is not confirmed, the owner is alerted. The strategy exit time (proposed default 15:15) and the safety-net time (proposed default 15:20) are config values, not constants. Neither has been checked against the broker's own auto-square-off time.

**Reduce-only exits (human review):** every exit order is reduce-only. The order manager rejects any order that would take a position past flat, counting the quantity already in working exit orders. An exit for more than the held quantity minus the working exit quantity is clipped to it, not rejected (decision 112). **Interface:** submit(approved\_order), cancel(order\_id), modify(order\_id, ...), on\_update(update). **Depends on:** risk output, broker adapters, instrument master, storage. **Used by:** portfolio and strategies (via on\_fill).

### 5.12 Broker adapters and simulated broker

**Common interface:** place\_order, modify\_order, cancel\_order, get\_orders, get\_positions, get\_margin, and an order-update stream. **Real adapters (Zerodha, Upstox, others later):** translate the canonical ID to the broker’s symbol or key at the last moment, use the authenticated session from the broker session manager (section 5.18), respect rate limits, map broker statuses to the internal state machine. **Simulated broker (backtest and paper):**

- Fill price: next available price after the signal, or bid/ask when quotes exist. Never the same bar that produced the signal.
- Limit orders fill only when price trades through. Stops trigger on price crossing.
- Slippage and spread model, configurable per instrument class. For options it is in premium points (the option's price), not index points (decision 116).
- Cost model: brokerage, STT, exchange charges, GST, stamp duty, loaded from a versioned table because rates change.
- Rejections for no quote and freeze-quantity breach, and for a client tag that is longer than 20 characters or not alphanumeric (decision 113). A simple margin check.
- Slippage is run as a grid of values and all are reported (decision 113).
- Expiry handling: a settle step at expiry, which is not a fill and may be at price 0 (decisions 114 and 115). It uses intrinsic value from the stored spot, an approximation of the exchange's closing value.
- In paper mode it fills from live hub quotes. In backtest from replayed data. **Depends on:** instrument master, clock, hub (simulated broker only). **Used by:** the order manager.

### 5.13 Portfolio and PnL

**Purpose:** the authoritative internal record of positions and PnL. **Responsibilities:** rebuild positions from fills (never from signals); key positions by (instrument\_id, broker, strategy\_id); realised and unrealised PnL using latest prices from the hub; apply fees; use average cost; day\_pnl is realised plus the change in unrealised since the day's first mark, net of fees; a position left over from an earlier day is possible and is flagged (decision 113); provide read-only views to strategies and risk; close the holdings of an expired contract by a settlement, a record apart from the fills (decision 114); in live mode reconcile against the broker’s positions on a schedule and raise an alert on mismatch. **Depends on:** fill events, hub, storage. **Used by:** risk, strategies, reporting.

### 5.14 Storage

**Purpose:** durable records.

- Raw tick journal: append-only files per day per feed, JSON lines. Bars that overlap a time the process was down are dropped. One file per exchange day and source. A half-written last line is skipped and cut off before appending; any other unreadable line stops the start.
- Market data: Parquet partitioned by date, underlying and expiry (options only), for ticks and bars, with strike and option type as real columns. Bars built from ticks, bars from the broker's history and the option history (research data, source tag optionhistory; card P5-7) are separate datasets: built, broker_history and option_history. Reached through MarketDataStore (core/interfaces.py). Timestamps are UTC nanoseconds, each bar stores start and end, prices and strikes are fixed-point (4 decimals); a value that does not fit is refused, never rounded, and refuses the whole write.
- A write replaces the (underlying, expiry) partitions its rows fall in, all instruments and timeframes of them at once. It is atomic: new files are forced to disk, then a manifest per date is replaced. A write that would leave a partition with fewer rows is refused, and nothing changes, unless allow_shrink is given; it returns the rows replaced and written. One writer at a time: a write or purge holds writer.lock in the market data folder, and a lock left by a killed writer is removed by hand. Only files the manifest names are read.
- End-of-day compaction (tools/compact_eod): every journaled tick is stored and the 1m bars are built by the hub's own code. A bar is left out if it overlaps a time the process was down, or if the journal does not show the day was heard at least (batch wait + bar grace) past its end; heard means the later of the last tick’s arrival and the clean-stop marker. A day with ticks but no calendar session is refused (NFO keeps NSE hours, BFO keeps BSE hours, special sessions included). If the bars cannot be written after the ticks, the message says to run again; --allow-shrink replaces data with fewer rows. Stored rows are counted again. Journals are kept.
- Operational data: SQLite to start (Postgres later) for orders, fills, settlements, positions, instrument master, run metadata. A restart applies stored fills and settlements in time order.
- Every record carries mode and run\_id. Backtest, paper and live never share a namespace. Stored fills and day marks are read back by run\_id in a backtest, so each run starts empty, and by mode in paper and live, so a position survives overnight.
- Exception, shared market data: imported and compacted data lives in data/market/ (config value storage.market\_data), read-only for runs. A bar built from two sources records both, and purging a source removes every bar that includes it.
- Exception, reference data only: instruments live in one shared database outside the run folders (config value storage.reference\_db), without mode or run\_id. Runs open it read-only; only the daily refresh writes it. A backtest records the snapshot id in its manifest; one on the option history records a dataset id instead (section 8).
- Retention: compress or archive journals after compaction.
- Market data from a broker or vendor: every stored tick and candle carries its source (for example zerodha), so that one source can be purged. Stored data stays private, is never committed to git and is never redistributed. Live feeds are reached only through FeedAdapter, so that another vendor can replace one without changing the profiles or the engine.

### 5.15 Reporting and monitoring

**Reports:** equity curve, drawdown, Sharpe and Sortino, win rate, per-trade log showing the intent next to the resolved contract, monthly returns, slippage versus expected (paper and live), daily PnL, reconciliation status, and a daily data-quality report for recorded market data. **Output:** HTML and Parquet. Optional Streamlit dashboard. **Alerts (Telegram):** feed switch, order reject, kill switch, reconciliation mismatch, strategy disabled, data gap. **Metrics:** tick rate, queue depth, tick-to-intent latency, feed lag. **Depends on:** storage, portfolio, hub. **Used by:** the operator.

### 5.16 Historical data importer

**Purpose:** load history once, then top it up. **Responsibilities:** import all the history the broker's API allows, with 12 months as the first target; the 2026 holdout is enforced by the backtest, not at import. Fetching (tools/import\_history.py, run by the owner, raw responses kept unchanged) is separate from parsing, which is offline. Storing (tools/history\_store.py) is offline too: each accepted day is written to the BROKER\_HISTORY dataset and storing again gives the same data. A refused day is not written, and neither is a day the calendar does not explain: from its first year a day is explained by a session or a listed special session, before it by being a weekday with candles only between 09:15 and 15:30 (decision 69). A broker candle is stamped with its start and a BarEvent with its end: the parser is the one place that converts, with bar\_end() of hub/bar\_builder. Read broker or vendor formats; map symbols to canonical IDs; validate (no missing sessions, sane prices, ordered timestamps, no duplicates); write partitioned Parquet; store instrument master snapshots by date. **Daily top-up:** the end-of-day compaction from paper or live sessions feeds the same store, so the dataset grows automatically. Recording your own option data from the first day is a priority because historical expired-option data is hard to obtain. **Data needed for the Supertrend backtest:** underlying 1m bars, option 1m bars including expired contracts, instrument master snapshots, holiday and expiry calendar, and extra history before the start date for warmup.

### 5.17 Market data recorder

**Purpose:** record NIFTY and SENSEX option chains every session, because backtests of option strategies need option data and data that was not recorded cannot be recovered later. The recorder should run every session from the first day a live feed works.

**Run profile:** record mode runs the feed layer, hub, journal and end-of-day compaction, with no strategies, risk, order manager or portfolio. It runs as its own service, so deploying or restarting a trading process never creates a recording gap.

**Instruments recorded**

| Item | Rule |
| --- | --- |
| Underlyings | NIFTY (NSE, segment NFO) and SENSEX (BSE, segment BFO) |
| Strikes | ATM ± 30 listed strikes per expiry, CE and PE: 122 contracts per expiry |
| Expiries | weekly\_nearest, weekly\_next, and the next monthly expiry not already included, de-duplicated by date |
| Also recorded | index spot, near-month future, India VIX |
| Total | about 737 instruments at most (366 per underlying plus extras); fewer in the last week of a month, when the weekly and monthly expiry fall on the same day |

As of 20 December 2026, NIFTY weekly options expire on Tuesdays and SENSEX weekly options on Thursdays. Monthly contracts expire on the last Tuesday (NSE) or last Thursday (BSE) of the month, and an expiry on a trading holiday moves to the previous trading day ([PhonePe Invest, 30 Jun 2026](https://www.phonepeinvest.com/buzz/insights/weekly-expiry-days-in-indian-fo-markets/)). Expiry dates come from the instrument dump and the calendar, never from a weekday rule.

**Subscription planner (hub):** before the open it builds the day’s list from the previous close, the chain and the expiry rules. During the day it adds each strike that enters ATM ± 30 as spot moves, and it drops nothing until the end of the day, so no series has a gap. Each addition is logged as (contract, entered\_at). It steps through the actual listed strikes, because spacing differs by underlying and expiry.

**Broker limits:** Zerodha allows up to 3 WebSocket connections per API key with 3,000 instruments each, and subscriptions beyond the cap fail with an error ([Kite Connect forum, Dec 2025 and Jan 2026](https://kite.trade/forum/discussion/15708/websocket-limit-behavior-subscribing-3000-instruments-per-connection-will-ticks-be-dropped)). About 737 instruments fit on one connection. The standby broker receives the same set. Its cap, and whether it serves BFO data for SENSEX, are verified at build time and by the startup check in section 5.4.

**Fields per update:** exchange timestamp, receive timestamp, canonical instrument ID, last price, best bid and ask with quantities, cumulative volume, open interest and feed source. Depth beyond the top of book is added only if a use exists. Each day also stores the chain snapshot, spot and futures at the same cadence as the options, and India VIX. Raw prices are stored, not Greeks, so IV and delta can be computed offline with any model later.

**Storage and volume (estimates, to be measured in the first week)**

| Layer | Rows per day | Size per day | Retention |
| --- | --- | --- | --- |
| Raw tick journal | a few million to about 16 million | hundreds of MB | deleted after compaction and validation |
| Compacted ticks (Parquet) | same | tens to a couple of hundred MB | as long as disk allows |
| 1-minute bars with OI and last bid/ask | about 275,000 | a few MB | permanent |
| Chain snapshot and window log | a few thousand | negligible | permanent |

Parquet partitions are date, underlying and expiry.

**Quality checks**

- At 09:15: compare expected, subscribed and ticking contract counts, and alert on any shortfall.
- During the session: alert when near-ATM contracts have no ticks for N minutes. Silence on far-OTM strikes is normal.
- After close: compare recorded 1m bars with the broker’s historical bars for a sample of contracts, check spot against put-call parity on liquid strikes, and check for duplicate or out-of-order timestamps.
- For the first weeks, journal both feeds to compare feed quality, then keep the active feed only if volume is a burden.

**Operations:** daily login and token refresh through the broker session manager (section 5.18), auto-start before the open, and disk-space and clock-sync monitoring. Storing Zerodha data carries a risk under its terms that the owner has accepted (decision 51); section 5.14 gives the rules for stored market data.

**Depends on:** feed layer, hub, instrument master, calendar, storage. **Used by:** backtests (as replay data) and reporting.

### 5.18 Broker session manager

**Location:** src/trading/sessions/. Feed adapters, instrument loaders and brokers receive the SessionManager interface from core and never import this package.

**Purpose:** own login, authorisation and token lifetime for every broker, so that feed adapters, order adapters, instrument master loaders and the recorder all use one valid session per broker.

**Responsibilities:**

- Authenticate each configured broker at startup and once a day, using that broker’s flow behind one common interface.
- Hold the access token in memory. Write it to disk only if the broker’s flow requires it, encrypted and readable only by the engine’s service account.
- Refresh or re-authenticate before expiry and on any authentication error, then notify the adapters so they reconnect.
- Publish session health (valid, expiring, expired, failed) and the expiry time on the event bus.
- Keep separate credential sets per mode and role: none in backtest, data credentials (DATA\_) only in record and paper, trading credentials only in live. Data credentials are treated as able to place orders until the broker is shown to issue read-only ones, so the market-data path is order-incapable by its code and by an endpoint allow-list.
- Load secrets by role, with the role in the secret name: DATA\_<broker>\_... and TRADING\_<broker>\_.... The session manager builds the name from the role and the broker, so a data feed cannot read trading keys. This is a real separation only if the broker issues separate read-only credentials, which is not verified.
- Support a manual fallback when automated login cannot complete (for example a one-time code): raise an alert and wait in an operator-needed state.
- Write an audit log of logins, refreshes and failures, with no secrets in it.

**Transport:** the market-data path reaches a broker only through MarketDataTransport, implemented in src/trading/sessions/transport.py, the one module of that path that may use the network. It offers named data calls and no free URL, method or message; every request passes an endpoint allow-list; redirects and environment proxy settings are not used; TLS is verified; every call has a timeout and a size limit; no URL, header or response body is logged or put in an exception. The login calls are a separate class that only the session provider uses.

**Interface:** session(broker) returns a Session (token, request headers, expiry; headers are empty where the transport builds them, as for Zerodha); ensure\_valid(broker); health(broker); on\_session\_renewed(callback).

**Rules:**

- Live and record modes refuse to start unless every broker they use has a valid session.
- If the primary feed’s session fails during the day, the failover manager treats that feed as unhealthy.
- If the order broker’s session fails, the order manager stops sending orders to it, then routes by the fallback policy or alerts.
- Credentials never appear in config files, logs, the journal, reports, or in backtest and paper builds that do not need them.

**Depends on:** config (secrets source), clock, storage (audit log), event bus. Problems are reported by publishing SystemAlert and SessionStatusChanged; the session manager never imports reporting. **Used by:** feed adapters, broker adapters, instrument master loaders, recorder.

**Implementation:** one session provider per broker behind a common base class. The clock schedules the daily login before the instrument master refresh. Secrets come from environment variables or a secrets manager. Each broker’s login flow, endpoints, token lifetime and second-factor handling are kept in a separate adapter notes document, because they change often.

**Compliance cautions:** check each broker’s terms before automating login. Rules for retail algorithmic and API trading in India, such as static IP registration or strategy registration, have been changing, so verify the current broker and exchange requirements before going live. This spec does not assume them.

## 6. Dependency map and lifecycle

| Module | Depends on | Used by |
| --- | --- | --- |
| Config and root | none | all |
| Clock, calendar | config | hub, features, strategies, risk, simulated broker, reports |
| Instrument master | config, storage | feed, hub, resolver, adapters, importer |
| Feed layer | instrument master, clock | hub |
| Hub | feed, clock, calendar, master, storage | features, resolver, risk, portfolio, simulated broker, reports |
| Feature engine | hub, feature library, calendar | strategies |
| Strategies | features, hub (read), portfolio (read) | resolver |
| Resolver | master, hub, calendar, clock | risk |
| Risk | portfolio, hub, master, config | OMS |
| OMS | risk, adapters, master, storage | portfolio, strategies |
| Broker adapters | master, clock, hub (simulated) | OMS |
| Portfolio | fills, hub, storage | risk, strategies, reports |
| Storage | config | most modules |
| Reporting | storage, portfolio, hub | operator |
| Market data recorder | feed layer, hub, instrument master, calendar, storage | backtests (replay data), reporting |
| Broker session manager | config (secrets), clock, storage, event bus | feed adapters, broker adapters, instrument master loaders, recorder |

The hub does not depend on strategies, the OMS, risk or the portfolio. The feature library does not depend on the hub.

The table above shows which modules work together at run time. Imports are stricter. Modules reach each other through the interfaces in core (for example FeedAdapter, MarketDataView and PortfolioView), passed in by the composition root. Each package may import itself and only the packages allowed by the dependency table in CLAUDE.md, which is the authoritative table (tests/test_architecture.py checks the code against it).

Nothing imports tools. The tools follow the same lint rules as every other package: no mode comparisons and no calls to the system time.

**Startup order:** config, clock and calendar, storage, broker sessions (login and verify), instrument master refresh and load, hub (journal replay), feature engine (warmup), portfolio (restore from fills, reconcile in live), risk, resolver, OMS and adapters, feed connection, strategies last, once features are ready and a fresh price exists. **Shutdown order:** stop strategies, cancel or confirm open orders per policy, flush the journal, disconnect feeds, close broker sessions, write the end-of-day summary, compact data.

## 7. End-to-end walkthrough (Supertrend on NIFTY)

1. The feed delivers a NIFTY spot tick. The hub updates latest and the 1m and 5m bars.
2. The 09:20 five-minute bar closes. The hub publishes a BarEvent.
3. The feature engine updates ATR and Supertrend. The trend flips to up. A FeatureEvent is published with ready set.
4. The Supertrend strategy emits OrderIntent BUY CE, ATM, weekly\_nearest, 2 lots.
5. The resolver reads fresh spot, finds ATM 26000, picks the expiry, and produces a ResolvedOrder for the canonical CE contract with quantity from the lot size.
6. Risk approves (size, margin, loss budget, quote sanity).
7. The OMS selects the broker, checks the mapping, tags the order with the tag derived from the intent ID and calls the adapter, which translates to the broker’s symbol.
8. The fill returns, the OMS updates the state machine, and the portfolio records the position.
9. The strategy receives on\_fill. Later, the opposite flip produces an exit intent carrying the held instrument\_id, which skips resolution.
10. Reports record the intent, resolved contract, fills, fees and slippage.

## 8. Backtest design

- ReplayFeed moves SimClock to each event’s arrival (section 5.4). The rest of the pipeline is unchanged, except that stored 1m bars go into the hub directly: a run on bars has no ticks, so no tick-level fill simulation.
- The instrument master and chain are as of each simulated date, including contracts that no longer exist.
- Warmup data before the start date is loaded and no trading occurs until features are ready.
- Lookahead rules: features use closed bars only; fills occur after the signal bar.
- Parameter studies use separate in-sample and out-of-sample periods. Each run records its config, data version and code version.
- Results from modelled (not recorded) option prices are labelled approximate.
- Special sessions (decision 74): by default a backtest leaves out Muhurat sessions and disaster-recovery drill days (5% price bands and no intraday products at brokers), with a config switch to include them. The switch is not built yet; the calendar gives each session its kind (decision 77).
- Option strikes in a bar replay (decision 104, card D-1): a strike of one expiry and side is a candidate at time t once a bar of it has closed by t on that day. An ATM choice farther than 100 points from spot is skipped, and the run reports the entries skipped for it. PremiumTarget is refused. A run on the option history records a dataset id, a SHA-256 over the source files' names, sizes and contents, in place of an instrument snapshot id.

## 9. Failure handling and safety

| Failure | Detection | Response |
| --- | --- | --- |
| Primary feed drops | Connection state, heartbeat, canary staleness | Switch to standby, gap-fill, alert |
| Spot price stale at resolution | Age check in resolver | Reject the intent |
| Order timeout | No acknowledgement | Query the order book before any retry. Same tag. |
| Broker reject | Status update | Map reason, alert, optionally route to the fallback broker |
| Process crash | Supervisor | Restart, replay journal, restore portfolio, reconcile, then resume |
| Position mismatch with broker | Scheduled reconciliation | Alert, block new orders for the affected instrument until resolved |
| Daily loss limit | Risk | Kill switch |
| Feature not ready | Readiness gate | Strategy receives no data |
| Missing broker mapping | Startup check and pre-submit check | Refuse start or reject the order |
| Strategy exception | Handler wrapper | Disable that strategy, alert, others continue |

## 10. Repository layout

```
trading/
  app/         engine (composition root), profile guards, command-line entry point
  core/        types, events, models, interfaces, bus, clock, calendar, config
  instruments/ master, chain, loaders per broker
  feeds/       base, zerodha, upstox, failover, replay
  hub/         hub, bar_builder, journal, subscription_planner
  features/    registry, engine, library/ (sma, ema, atr, supertrend, ...)
  strategies/  base, supertrend/
  execution/   resolver, risk, oms, router, brokers/ (base, zerodha, upstox, simulated)
  sessions/    session manager, per-broker login
  portfolio/   positions, pnl, reconcile
  storage/     parquet, sqlite, journal
  reporting/   metrics, reports, alerts
  tools/       import_history, run_backtest, compact_eod, run_recorder
config/        run configs, strategy configs, cost tables, calendars/ (versioned data, committed)
tests/         unit, integration, golden_replay
```

## 11. Testing strategy

- Unit tests per module with fakes: fake feed, fake clock, fake broker.
- Feature tests: incremental result equals vectorised result; known Supertrend values checked against a reference calculation.
- Golden replay: a recorded day through the full pipeline gives identical bars, features, intents and fills on every run.
- Failover chaos test: kill the primary mid-session in a replayed day and compare bars with the no-failure run.
- Resolver tests: the same intent resolved on several historical dates gives the expected strikes, and a retry never changes the strike.
- OMS tests: timeout then retry creates no duplicate order.
- Parity test: the same strategy and data in backtest and paper gives matching signals.
- Safety tests: paper and backtest builds cannot load live credentials.

## 12. Implementation plan

| Phase | Deliverable | Exit criteria |
| --- | --- | --- |
| 0 | Repo, events, bus, config, clock, calendar | Unit tests pass, SimClock drives a toy loop |
| 1 | Instrument master with one broker loader and chain queries | Symbols round-trip, expired contracts kept |
| 2 | Replay feed, hub, bar builder, journal, importer | Golden replay of a stored day reproduces bars |
| 3 | Feature engine, library (SMA, EMA, ATR, Supertrend), warmup | Features match reference, readiness gate works |
| 4 | Strategy framework and Supertrend strategy | Signals match an independent calculation |
| 5 | Resolver, risk, OMS, simulated broker, portfolio, reports | End-to-end backtest with costs and a trade log |
| 6 | One live feed adapter | Paper mode runs a full session and journals data |
| 7 | One real broker adapter, reconciliation, kill switch | Live with 1 lot, reconciled daily |
| 8 | Second broker feed and order adapter, failover | Chaos test passes, no engine changes needed |
| 9 | Dashboard, alerts, strategy template | A second strategy is added without touching the engine |

Phase 8 is the real validation of the design: if a second broker requires engine changes, the interfaces need rework.

The recorder (section 5.17) does not wait for phase 6. As soon as phase 2 is done, the first live feed adapter (P6-1) and a minimal recorder (P6-3) are pulled forward, so data is collected while phases 3 to 5 are built. It should then run every session, because option data that was not recorded cannot be recovered later.

## 13. Risks, assumptions and open questions

- Historical option data, especially expired contracts, is the largest dependency. Source, cost and licensing are open.
- Broker API limits, WebSocket caps and authentication flows change. Each adapter needs version notes and a contract test.
- Exchange rules (lot sizes, expiry days, freeze quantities, charges) change. They are data, loaded from versioned tables and checked against current circulars.
- Backtest fill realism governs trust in results. The simulated broker needs calibrating against paper and live slippage.
- Open: which two brokers first, tick or 1m data as the backtest base, SQLite versus Postgres, deployment target (local machine or cloud VM), and whether option-specific features are needed in v1.
- Assumption: a single process is sufficient for v1 load.

## 14. Future extension points

- Greeks and volatility analytics: a module between the hub and the strategies that consumes spot and option quotes and publishes a MarketContext event. It needs no change to the hub or feature engine beyond another feature source.
- Strategy selector: subscribes to MarketContext and sets each strategy to enabled, disabled or reduce-only with a size multiplier. It never places orders.
- Portfolio greeks limits in risk and a greeks manager for hedging and exits, sending intents through the normal path.
- A Greeks provider that enables DeltaTarget through the GreeksProvider interface (section 5.9).
- Multi-leg baskets with leg sequencing in the OMS.
- Process-level scaling: strategies in worker processes subscribing to the hub over a local message queue.
