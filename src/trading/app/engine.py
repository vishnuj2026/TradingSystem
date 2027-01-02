"""The composition root (spec section 5.1). The only place that knows the run profile.

One thing is built so far: a backtest, whose strategies give intents that nothing acts on. A
ReplayFeed drives the SimClock, so that a timer fires at its simulated time and before a later
event. It replays ticks (fake ones by default, or recorded days) through the bus, or stored 1m
bars into the hub.

start() goes in this order (card P3-4): the stored 1m bars of earlier sessions are read and given
to the hub; the hub restores today's journal, if there is a journal folder; the feature engine
warms up from the hub's closed bars; only then does the feed start. So no strategy sees anything
before that is done.

A critical fault, or the kill switch, stops the run and tells the owner. Nothing calls
reset_fault() here: a backtest with a fault ends FAILED (decision 21). A failing feature is not a
fault of the bus: the run goes on, so that ticks are still journaled, the owner is told at once,
and a backtest ends FAILED.

With instrument data, each OrderIntent goes to the contract resolver (card P5-1) and comes back
on the bus as a ResolvedOrder or a ResolutionReject. A run with no instrument data resolves nothing.

The portfolio (card P5-5) is built from FillEvents and hears them before the strategies do. With a
database of fills it is rebuilt at start(), before any strategy runs.

With a simulator section in the configuration there is a simulated broker (card P5-4). It hears
bars after the portfolio and before the strategies, and what it does goes on the bus. An option
held past the close of its expiry day is settled at its intrinsic value on the last stored spot bar
of that day (decisions 114 and 115). The settle step is not a fill.

With a risk section there is a risk engine and kill switch (card P5-2). It watches the day's loss,
is told of a failed feature engine or a disabled strategy, and keeps the kill switch.

With both there is an order manager (card P5-3): a ResolvedOrder is checked, sent and followed to
its end. A kill then cancels and flattens and the run goes on to its end, marked KILLED; a failed
feature engine flattens the account; a disabled strategy's own positions are flattened; and the
safety net closes what is held at its configured time. Without an order manager nothing turns a
ResolvedOrder into an order, and a kill stops the run. A kill switch found on at start() does not
stop the run.

Strategies are built and checked before anything runs (card P4-1). One that fails is disabled;
the run goes on to the end and is marked FAILED.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from trading.app.fakes import (
    FAKE_START,
    REPLAY_EXCHANGE,
    REPLAY_FEED,
    FakeJournal,
    FakeNotifier,
    ToyStrategy,
    fake_ticks,
)
from trading.app.profiles import (
    ProfileError,
    check_calendar_coverage,
    check_profile,
    check_snapshot_freshness,
    storage_namespace,
)
from trading.core.bus import Fault, InProcessEventBus
from trading.core.calendar import CalendarError, load_calendar
from trading.core.clock import EXCHANGE_TZ, RealClock, SimClock
from trading.core.config import HubConfig, RiskConfig, RunConfig, SimulatorConfig
from trading.core.errors import SafeMessageError
from trading.core.events import (
    BarEvent,
    Event,
    FeatureEvent,
    FillEvent,
    KillSwitchTriggered,
    OrderIntent,
    OrderUpdate,
    ResolutionReject,
    ResolvedOrder,
    SessionStatusChanged,
    SystemAlert,
    TickEvent,
)
from trading.core.interfaces import (
    Calendar,
    Clock,
    ContractResolver,
    InstrumentError,
    MarketDataStore,
    MarketDataView,
    PortfolioView,
)
from trading.core.log_setup import make_run_id
from trading.core.models import InstrumentRecord, InstrumentSnapshot, TradingSession
from trading.core.types import (
    BarDataset,
    BrokerName,
    InstrumentId,
    Mode,
    Need,
    OptionType,
    SessionKind,
    SessionState,
    Severity,
    StrategyId,
    Timeframe,
)
from trading.execution.brokers.costs import CostError, CostTable, load_costs
from trading.execution.brokers.simulated import SimulatedBroker, intrinsic_value
from trading.execution.killswitch import MemoryRiskState
from trading.execution.oms import MemoryOrderStore, OrderManager
from trading.execution.resolver import FirstBarEnd, Resolver, TradedStrikes
from trading.execution.risk import RiskEngine
from trading.execution.router import Router
from trading.execution.squareoff import SafetyNet
from trading.features.base import FeatureError
from trading.features.engine import FeatureEngine, SessionFor
from trading.features.registry import FeatureRegistry
from trading.feeds.replay import ReplayError, ReplayFeed, ReplaySource, tick_events
from trading.hub.bar_builder import MINUTE_BARS, BarBuilder, bar_end
from trading.hub.hub import MarketDataHub
from trading.hub.journal import FileJournal, JournalError
from trading.instruments.master import SnapshotInstrumentMaster
from trading.portfolio.pnl import Portfolio
from trading.storage.sqlite import SqliteFillStore, SqliteInstrumentStore, StorageError
from trading.strategies.base import PluginStrategy, StrategyError
from trading.strategies.loader import StrategyTypes, discover, load
from trading.strategies.runner import OptionTypeOf, StrategyRunner

_HEARTBEAT = timedelta(seconds=5)
_TOY_TICKS = 30
_KILL_SOURCE = object()  # the kill switch, among the things the owner is told about

_log = logging.getLogger(__name__)


class Notifier(Protocol):
    """Tells the owner directly, without the bus."""

    def notify(self, message: str) -> None: ...


class RunStatus(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    RUNNING = "RUNNING"
    FINISHED = "FINISHED"  # the data ran out
    STOPPED = "STOPPED"  # stop() was called
    KILLED = "KILLED"  # the kill switch
    FAILED = "FAILED"  # a critical fault or an error


@dataclass(frozen=True)
class _Simulation:
    """What the simulated broker and the settle step are built from."""

    settings: SimulatorConfig
    costs: CostTable
    data: InstrumentSnapshot
    spot_instruments: Mapping[str, InstrumentId]


class _Settler:
    """The settle step (decision 114): after the close of a contract's expiry day, what is held of
    it closes at its intrinsic value. The spot close stands for the exchange's closing value,
    which is not stored, so the result is an approximation (decision 115).
    """

    def __init__(
        self,
        *,
        clock: Clock,
        market: MarketDataView,
        portfolio: Portfolio,
        broker: SimulatedBroker,
        simulation: _Simulation,
        session_for: SessionFor,
        report_delay: timedelta,
    ) -> None:
        self._clock = clock
        self._market = market
        self._portfolio = portfolio
        self._broker = broker
        self._costs = simulation.costs
        self._spots = simulation.spot_instruments
        self._records = {r.instrument_id: r for r in simulation.data.records}
        self._session_for = session_for
        self._report_delay = report_delay
        self._pending: dict[InstrumentId, datetime] = {}  # contract -> close of its expiry day

    def restore(self) -> None:
        """After the portfolio's restore: give the broker what is held, and watch its expiry."""
        positions = self._portfolio.positions()
        self._broker.restore(positions, self._portfolio.realised_total())
        for position in positions:
            self._watch(position.instrument_id)

    def on_fill(self, fill: FillEvent) -> None:
        self._watch(fill.instrument_id)

    def sweep(self) -> None:
        """At the end of the data: a contract whose expiry day has closed is settled. One whose
        day has not closed stays held.
        """
        now = self._clock.now()
        for instrument_id, close in tuple(self._pending.items()):
            if close <= now:
                self._settle(instrument_id)

    def _record(self, instrument_id: InstrumentId) -> InstrumentRecord:
        record = self._records.get(instrument_id)
        if record is None:
            raise SettlementError("a held contract is not in this run's instrument data")
        return record

    def _watch(self, instrument_id: InstrumentId) -> None:
        if instrument_id in self._pending:
            return
        expiry = self._record(instrument_id).expiry
        if expiry is None:
            return
        session = self._session_for(instrument_id, expiry)
        if session is None:
            raise SettlementError("the calendar has no session on a contract's expiry day")
        self._pending[instrument_id] = session.close
        # Just after the last bar of the day is published.
        due = session.close + self._report_delay + timedelta(milliseconds=1)
        self._clock.call_at(due, partial(self._settle, instrument_id), critical=True)

    def _settle(self, instrument_id: InstrumentId) -> None:
        close = self._pending.pop(instrument_id, None)
        if close is None:  # the sweep or the timer has done it
            return
        self._broker.cancel_contract(instrument_id, "the contract expired")
        record = self._record(instrument_id)
        expiry, strike, opt_type = record.expiry, record.strike, record.opt_type
        if expiry is None or strike is None or opt_type is None:
            raise SettlementError("only an option can be settled")
        spot = self._spots.get(record.underlying or "")
        bars = () if spot is None else self._market.bars(spot, MINUTE_BARS, 1)
        if not bars or bars[-1].start_ts.astimezone(EXCHANGE_TZ).date() != expiry:
            raise SettlementError("there is no spot bar of the expiry day to settle against")
        if bars[-1].end_ts != close:
            _log.warning("%s is settled on a spot bar before the close", instrument_id)
        price = intrinsic_value(opt_type, strike, bars[-1].close)
        fees: list[Decimal] = []

        def fees_for(_broker: BrokerName, quantity: int) -> Decimal:
            fees.append(self._costs.settlement(expiry, price, quantity).total)
            return fees[-1]

        count = self._portfolio.settle(instrument_id, price, close, fees_for)
        self._broker.settled(instrument_id, price, sum(fees, Decimal(0)))
        if count:
            _log.info("%s expired: %d holding(s) settled", instrument_id, count)


@dataclass(frozen=True)
class _Risk:
    """What the risk engine is built from."""

    settings: RiskConfig
    data: InstrumentSnapshot


_BROKEN_SESSION = (SessionState.EXPIRED, SessionState.FAILED, SessionState.OPERATOR_NEEDED)


class SettlementError(SafeMessageError):
    """An expired contract cannot be settled."""


class Engine:
    """Build one with build_engine()."""

    def __init__(
        self,
        *,
        run_id: str,
        log_file: Path | None,
        source: ReplaySource,
        instruments: Sequence[InstrumentId],
        notifier: Notifier,
        calendar: Calendar,
        hub_settings: HubConfig,
        journal_dir: Path | None,
        resume_at: datetime | None,
        registry: FeatureRegistry | None,
        warmup_bars: int,
        history: MarketDataStore | None,
        history_dataset: BarDataset,
        strategies: Sequence[PluginStrategy[Any]],
        portfolio: PortfolioView | None,
        fill_store: SqliteFillStore | None,
        option_type_of: OptionTypeOf,
        resolver_for: Callable[[MarketDataView], ContractResolver] | None,
        simulation: _Simulation | None,
        risk: _Risk | None,
    ) -> None:
        self.run_id = run_id
        self.log_file = log_file
        self.status = RunStatus.NOT_STARTED
        self._instruments = tuple(instruments)
        self._notifier = notifier
        self._notified: list[object] = []  # what the owner has already been told about
        self._calendar = calendar
        self._killed = False  # while running, with an order manager
        self.risk: RiskEngine | None = None
        self.oms: OrderManager | None = None
        self._safety_net: SafetyNet | None = None

        self.bus = InProcessEventBus(self._on_fault)
        if resume_at is None:
            # The clock starts where the data starts; this reads the first event and no more.
            first = next(source(frozenset(self._instruments)), None)
            resume_at = FAKE_START if first is None else first[0]
        self.clock = SimClock(
            resume_at,
            self.bus.report_critical_failure,
            lambda: self.bus.faulted,
            self._on_reporter_failed,
        )
        self.journal = FakeJournal()

        def session_for(_instrument: InstrumentId, day: date) -> TradingSession | None:
            return calendar.session(REPLAY_EXCHANGE, day)

        self._session_for: SessionFor = session_for
        self._history = history
        self._history_dataset = history_dataset
        self.hub = MarketDataHub(self.clock, self.bus, hub_settings, session_for)
        for instrument in self._instruments:
            self.hub.register_need(instrument, MINUTE_BARS)
        self.features: FeatureEngine | None = None
        if registry is not None:
            for instrument, timeframe in registry.series:
                try:
                    self.hub.register_need(instrument, timeframe)
                except ValueError as error:
                    raise ProfileError(f"a strategy needs bars the hub cannot build: {error}") \
                        from None
            self.features = FeatureEngine(
                registry,
                self.bus,
                session_for,
                warmup_bars=warmup_bars,
                on_failure=self._on_features_failed,
            )
            for (_, timeframe), bars in self.features.targets.items():
                if bars > hub_settings.closed_bars:
                    raise ProfileError(
                        f"warm-up of a {timeframe} series needs {bars} bars, and the hub keeps "
                        f"{hub_settings.closed_bars} (hub.closed_bars)"
                    )
        self.portfolio: Portfolio | None = None
        if portfolio is None:
            self.portfolio = Portfolio(self.clock, self.hub, fill_store, self._on_leftover)
            portfolio = self.portfolio
        self.runners: tuple[StrategyRunner, ...] = ()
        if self.features is not None:  # a strategy always has needs, so it has features
            self.runners = tuple(
                StrategyRunner(
                    strategy,
                    bus=self.bus,
                    features=self.features,
                    clock=self.clock,
                    market=self.hub,
                    portfolio=portfolio,
                    option_type_of=option_type_of,
                    on_failure=partial(self._on_strategy_failed, strategy),
                )
                for strategy in strategies
            )
        self.resolver = None if resolver_for is None else resolver_for(self.hub)
        self.broker: SimulatedBroker | None = None
        self._settler: _Settler | None = None
        if simulation is not None:
            assert self.portfolio is not None  # build_engine refuses one that is passed in
            self.broker = SimulatedBroker(
                clock=self.clock,
                market=self.hub,
                master=SnapshotInstrumentMaster(simulation.data),
                records=simulation.data.records,
                session_for=session_for,
                settings=simulation.settings,
                costs=simulation.costs,
                report_delay=self.hub.bar_delay,
                emit=self.bus.publish,
            )
            self._settler = _Settler(
                clock=self.clock,
                market=self.hub,
                portfolio=self.portfolio,
                broker=self.broker,
                simulation=simulation,
                session_for=session_for,
                report_delay=self.hub.bar_delay,
            )
        if risk is not None:
            underlyings = {r.instrument_id: r.underlying for r in risk.data.records}
            self.risk = RiskEngine(
                clock=self.clock,
                market=self.hub,
                portfolio=portfolio,
                master=SnapshotInstrumentMaster(risk.data),
                underlying_of=underlyings.get,
                session_for=session_for,
                settings=risk.settings,
                state=MemoryRiskState() if fill_store is None else fill_store,
                emit=self.bus.publish,
                margin=None if self.broker is None else self.broker.margin,
                working=lambda: () if self.oms is None else self.oms.working(),
            )
        if risk is not None and self.risk is not None and self.broker is not None:
            self.oms = OrderManager(
                clock=self.clock,
                portfolio=portfolio,
                master=SnapshotInstrumentMaster(risk.data),
                risk=self.risk,
                router=Router((self.broker,)),
                store=MemoryOrderStore() if fill_store is None else fill_store,
                emit=self.bus.publish,
                flatten_on_kill=bool(risk.settings.flatten_on_kill),
            )
            at = risk.settings.safety_net_time
            if at is not None:
                self._safety_net = SafetyNet(
                    clock=self.clock,
                    at=at,
                    session_on=lambda day: calendar.session(REPLAY_EXCHANGE, day),
                    fire=self.oms.square_off,
                )
        self.feed = ReplayFeed(
            source,
            self.clock,
            dispatch=self._dispatch,
            running=self._running,
            bar_delay=lambda: self.hub.bar_delay,
        )
        self.strategy = ToyStrategy()
        self.tick_journal = None if journal_dir is None else FileJournal(journal_dir, self.clock)

        # Every subscription states `critical` (decision 21).
        self.bus.subscribe(KillSwitchTriggered, self._on_kill_switch, critical=True)
        self.bus.subscribe(Event, self.journal.record, critical=True)
        if self.tick_journal is not None:
            self.bus.subscribe(TickEvent, self.tick_journal.append, critical=True)
        # Before the strategies, so that they see the tick's data in the hub.
        self.bus.subscribe(TickEvent, self.hub.on_tick, critical=True)
        # Before the strategies too: one that asks after a fill sees the new position.
        if self.portfolio is not None:
            self.bus.subscribe(FillEvent, self.portfolio.on_fill, critical=True)
            self.bus.subscribe(TickEvent, self.portfolio.on_tick, critical=True)
            self.bus.subscribe(BarEvent, self.portfolio.on_bar, critical=True)
        if self.broker is not None and self._settler is not None:
            self.bus.subscribe(FillEvent, self._settler.on_fill, critical=True)
            self.bus.subscribe(BarEvent, self.broker.on_bar, critical=True)
        # After the portfolio, so that it watches the loss with the event counted.
        if self.risk is not None:
            self.bus.subscribe(FillEvent, self.risk.on_fill, critical=True)
            self.bus.subscribe(BarEvent, self.risk.on_bar, critical=True)
            self.bus.subscribe(SessionStatusChanged, self._on_session, critical=True)
        # After the risk engine, and before the resolver and the strategies.
        if self.oms is not None:
            self.bus.subscribe(OrderIntent, self.oms.on_intent, critical=True)
            self.bus.subscribe(ResolvedOrder, self.oms.on_resolved, critical=True)
            self.bus.subscribe(OrderUpdate, self.oms.on_update, critical=True)
            self.bus.subscribe(FillEvent, self.oms.on_fill, critical=True)
            self.bus.subscribe(ResolutionReject, self.oms.on_resolution_reject, critical=True)
            self.bus.subscribe(BarEvent, self.oms.on_bar, critical=True)
            self.bus.subscribe(SessionStatusChanged, self.oms.on_session, critical=True)
            self.bus.subscribe(KillSwitchTriggered, self.oms.on_kill_switch, critical=True)
        if self.features is not None:
            self.bus.subscribe(BarEvent, self.features.on_bar, critical=False)
        self.bus.subscribe(TickEvent, self.strategy.on_tick, critical=False)
        for runner in self.runners:
            self.bus.subscribe(FeatureEvent, runner.gate, critical=False)
            self.bus.subscribe(TickEvent, runner.on_tick, critical=False)
            self.bus.subscribe(FillEvent, runner.on_fill, critical=False)
        if self.resolver is not None:
            self.bus.subscribe(OrderIntent, self._on_intent, critical=False)

    def start(self) -> None:
        """Run to the end of the data, or until stopped, killed or failed."""
        if self.status is not RunStatus.NOT_STARTED:
            raise ReplayError(f"an engine starts only once; this one is {self.status}")
        self.status = RunStatus.RUNNING
        self.clock.call_at(self.clock.now() + _HEARTBEAT, self._heartbeat)
        try:
            self._load_history()
            self._restore()
            if self.portfolio is not None:
                self.portfolio.restore()
            if self._settler is not None:
                self._settler.restore()
            self._restore_risk()
            if self.oms is not None:
                _complete(self.oms.restore())
            if self._safety_net is not None:
                self._safety_net.start()
            self._warm_up()
            for runner in self.runners:
                runner.start()
            asyncio.run(self._replay())
            if self._running():
                self._end_of_data()
        except Exception:
            self.status = RunStatus.FAILED
            raise
        finally:
            self._flush_journal()
        if self._running():
            self.status = RunStatus.KILLED if self._killed else RunStatus.FINISHED
        self._stop_strategies()
        self._mark_clean_stop()
        # Only after the journal is marked: it heard the whole day.
        if (self.features is not None and self.features.failed) or any(
            runner.disabled for runner in self.runners
        ):
            self.status = RunStatus.FAILED

    def _end_of_data(self) -> None:
        """Cancel what is still working and settle what has expired."""
        if self.broker is None or self._settler is None:
            return
        if self.oms is not None:
            self.oms.close()
        self.broker.end_of_data()
        self._dispatch()
        try:
            self._settler.sweep()
        except Exception as error:  # as for the same failure on the timer
            self.bus.report_critical_failure(self._settler, error, self.clock.now())
        self._dispatch()

    def resume_strategies(self) -> None:
        """After a fault reset: close the feature gates, and have each strategy's on_resume
        called once its gate re-opens. Nothing resets a fault in v1, so only a test calls this.
        """
        if self.features is not None:
            self.features.close_gate()
        for runner in self.runners:
            runner.await_resume()

    def stop(self) -> None:
        """Accept no more events. Does nothing if the run has already ended."""
        if self.status in (RunStatus.NOT_STARTED, RunStatus.RUNNING):
            self.status = RunStatus.STOPPED
            _log.info("engine stopped")

    def kill(self, reason: str = "operator") -> None:
        """The kill switch. The risk engine, if there is one, keeps it on until it is cleared.
        With an order manager a running run goes on, so that it can cancel and flatten.
        """
        if self.risk is not None:
            self.risk.trigger_kill_switch(reason, "operator")
        if self.oms is not None and self._running():
            _log.critical("kill switch: %s", reason)
            self._killed = True
        else:
            _log.critical("kill switch: %s; stopping", reason)
            if self.status is not RunStatus.FAILED:
                self.status = RunStatus.KILLED
        self._notify_once(_KILL_SOURCE, f"kill switch: {reason}")

    def _running(self) -> bool:
        # A method, because mypy would otherwise assume a handler cannot change the status.
        return self.status is RunStatus.RUNNING

    def _stop_strategies(self) -> None:
        if self.status in (RunStatus.FINISHED, RunStatus.STOPPED):
            for runner in self.runners:
                runner.stop()
            self._dispatch()  # a failing on_stop raises an alert

    def _load_history(self) -> None:
        """Give the hub the stored 1m bars of the regular sessions before today, as far back as
        the longest warm-up needs. Muhurat and drill days are in no warm-up.
        """
        store, features = self._history, self.features
        if store is None or features is None:
            return
        today = self.clock.now().astimezone(EXCHANGE_TZ).date()
        missing = dict(features.targets)  # series -> bars still to find
        instruments = frozenset(instrument for instrument, _ in missing)
        higher = tuple({timeframe for _, timeframe in missing})
        days: list[list[BarEvent]] = []
        for day in reversed(store.trade_dates(self._history_dataset)):
            if not any(count > 0 for count in missing.values()):
                break
            if day >= today:
                continue
            try:
                sessions = {i: self._session_for(i, day) for i in instruments}
            except CalendarError:  # older than the calendar covers
                break
            stored = store.read_bars(self._history_dataset, day, instruments, MINUTE_BARS)
            usable: list[BarEvent] = []
            builders: dict[TradingSession, BarBuilder] = {}
            for bar in (s.bar for s in stored):
                session = sessions[bar.instrument_id]
                if session is None or session.kind is not SessionKind.REGULAR:
                    continue
                if not _is_minute_of(session, bar):
                    continue
                usable.append(bar)
                builder = builders.get(session)
                if builder is None:
                    builder = builders[session] = BarBuilder(session, higher)
                _count(missing, (c.bar for c in builder.on_bar(bar)))
            for session, builder in builders.items():
                _count(missing, (c.bar for c in builder.close_due(session.close)))
            days.append(usable)
        found = ", ".join(
            f"{instrument} {timeframe} {target - missing[instrument, timeframe]}"
            for (instrument, timeframe), target in features.targets.items()
        )
        _log.info("stored history: %d day(s) read; bars found: %s", len(days), found)
        self.hub.load_history(bar for usable in reversed(days) for bar in usable)

    def _warm_up(self) -> None:
        if self.features is not None:
            today = self.clock.now().astimezone(EXCHANGE_TZ).date()
            self.features.warm_up(self.hub.bars, today=today)

    def _restore(self) -> None:
        """Give the hub back what the journal holds for today. Nothing is published."""
        if self.tick_journal is None:
            return
        now = self.clock.now()
        day = now.astimezone(EXCHANGE_TZ).date()
        ticks = (e for e in self.tick_journal.replay(day) if isinstance(e, TickEvent))
        gap = self.hub.restore(ticks, self.tick_journal.gaps(day), now)
        if gap is not None:
            self.tick_journal.record_gap(*gap)

    def _mark_clean_stop(self) -> None:
        """Tells the compaction that the journal heard the day up to now. Only for a run that
        finished or was stopped: after a kill or a fault the last bar is left to be dropped.
        """
        ended_cleanly = self.status in (RunStatus.FINISHED, RunStatus.STOPPED)
        if self.tick_journal is None or not ended_cleanly:
            return
        try:
            self.tick_journal.mark_clean_stop()
        except JournalError as error:
            self.bus.report_critical_failure(self.tick_journal, error, self.clock.now())
            self._dispatch()

    def _flush_journal(self) -> None:
        if self.tick_journal is None:
            return
        try:
            self.tick_journal.flush()
        except JournalError as error:
            self.bus.report_critical_failure(self.tick_journal, error, self.clock.now())
            self._dispatch()

    async def _replay(self) -> None:
        await self.feed.connect()
        await self.hub.subscribe(self.feed)
        events = self.feed.events()
        try:
            async for event in events:
                self._deliver(event)
        finally:
            await events.aclose()
            await self.feed.close()

    def _deliver(self, event: TickEvent | BarEvent) -> None:
        """A tick goes on the bus. A stored bar goes to the hub, which publishes it in its turn."""
        if isinstance(event, TickEvent):
            self.bus.publish(event)
        else:
            try:
                self.hub.on_bar(event)
            except Exception as error:  # the hub is critical, however it is called
                self.bus.report_critical_failure(self.hub, error, self.clock.now())
        self._dispatch()

    def _dispatch(self) -> None:
        # After an unreportable failure the bus does not know it should hold non-critical
        # handlers back, so nothing more is delivered.
        if self.clock.reporter_failed:
            return
        self.bus.dispatch_pending()
        # What the order manager queued goes to the broker, and what that says is delivered.
        while self.oms is not None and self.oms.pending and not self.clock.reporter_failed:
            try:
                _complete(self.oms.send_next())
            except Exception as error:
                self.bus.report_critical_failure(self.oms, error, self.clock.now())
            self.bus.dispatch_pending()

    def _heartbeat(self) -> None:
        now = self.clock.now()
        self.bus.publish(
            SystemAlert(ts=now, severity=Severity.INFO, message="heartbeat", module=__name__)
        )
        self.clock.call_at(now + _HEARTBEAT, self._heartbeat)

    def _on_intent(self, intent: OrderIntent) -> None:
        assert self.resolver is not None
        self.bus.publish(self.resolver.resolve(intent, self.clock.now()))

    def _on_leftover(self, count: int) -> None:
        self.bus.publish(
            SystemAlert(
                ts=self.clock.now(),
                severity=Severity.WARNING,
                message=f"{count} position(s) left from an earlier day",
                module=__name__,
            )
        )

    def _restore_risk(self) -> None:
        if self.risk is None:
            return
        self.risk.restore()
        if self.risk.killed:
            self._notify_once(_KILL_SOURCE, "the kill switch is still on")

    def _on_session(self, event: SessionStatusChanged) -> None:
        if self.risk is not None and event.state in _BROKEN_SESSION:
            state = event.state.value.lower()
            self.risk.connection_fault(f"the {event.broker} session is {state}")

    def _on_features_failed(self, message: str) -> None:
        if self.risk is not None:
            self.risk.reduce_only("the feature engine failed")
        self._flatten(None, "the feature engine failed")
        self._notify_once(self.features, message)

    def _on_strategy_failed(self, strategy: PluginStrategy[Any], message: str) -> None:
        if self.risk is not None:
            self.risk.block_strategy(strategy.id)
        self._flatten(strategy.id, "the strategy is disabled")
        self._notify_once(strategy, message)

    def _flatten(self, strategy_id: StrategyId | None, reason: str) -> None:
        if self.oms is None:
            return
        try:
            self.oms.flatten(strategy_id, reason)
        except Exception as error:
            self.bus.report_critical_failure(self.oms, error, self.clock.now())

    def _on_kill_switch(self, event: KillSwitchTriggered) -> None:
        self.kill(f"{event.triggered_by}: {event.reason}")

    def _on_fault(self, fault: Fault) -> None:
        self._fail(fault.source, fault.message)

    def _on_reporter_failed(self) -> None:
        self._fail(self, "a critical timer failed and the failure could not be reported")

    def _fail(self, source: object, message: str) -> None:
        _log.critical("%s; stopping", message)
        self.status = RunStatus.FAILED
        if self.risk is not None:  # decision 21: nothing new opens after a critical fault
            self.risk.reduce_only("a critical fault", keep=False)
        self._notify_once(source, message)

    def _notify_once(self, source: object, message: str) -> None:
        if source in self._notified:
            return
        self._notified.append(source)
        try:
            self._notifier.notify(message)
        except Exception:
            _log.critical("the notifier failed: the owner has not been told", exc_info=True)


def _complete(work: Coroutine[Any, Any, None]) -> None:
    """Run a coroutine that a replay's broker answers without waiting."""
    try:
        work.send(None)
    except StopIteration:
        return
    work.close()
    raise RuntimeError("in a replay the broker must answer at once")


def _is_minute_of(session: TradingSession, bar: BarEvent) -> bool:
    try:
        return bar.end_ts == bar_end(bar.start_ts, MINUTE_BARS, session)
    except ValueError:
        return False


def _count(missing: dict[tuple[InstrumentId, Timeframe], int], bars: Iterable[BarEvent]) -> None:
    for bar in bars:
        series = (bar.instrument_id, bar.timeframe)
        if series in missing:
            missing[series] -= 1


def log_file_path(config: RunConfig, run_id: str) -> Path | None:
    """Live and record also log to a file in their storage folder; the others do not."""
    if config.mode in (Mode.LIVE, Mode.RECORD):
        return storage_namespace(config, run_id) / f"{run_id}.log"
    return None


def build_engine(
    config: RunConfig,
    *,
    confirm_live: bool = False,
    notifier: Notifier | None = None,
    ticks: Sequence[TickEvent] | None = None,
    source: ReplaySource | None = None,
    instruments: Sequence[InstrumentId] = (),
    wall_clock: Clock | None = None,
    journal_dir: Path | None = None,
    resume_at: datetime | None = None,
    needs: Sequence[Need] = (),
    history: MarketDataStore | None = None,
    history_dataset: BarDataset = BarDataset.BROKER_HISTORY,
    strategy_types: StrategyTypes | None = None,
    portfolio: PortfolioView | None = None,
    option_type_of: OptionTypeOf | None = None,
    instrument_data: InstrumentSnapshot | None = None,
    first_bar_end: FirstBarEnd | None = None,
    fills_db: Path | None = None,
    run_id: str | None = None,
) -> Engine:
    """Check the profile, then build the engine for it. Raises ProfileError and builds nothing.

    The data of a backtest is a replay `source` and the `instruments` to subscribe, or `ticks`
    held in memory, whose instruments are all subscribed. `notifier` and `ticks` default to the
    Phase 0 fakes; `wall_clock`, which says what today is, to the real clock. Without
    `journal_dir` nothing is written. `resume_at` is when a restarted run came back, if that is not
    the time of its first event.

    `needs` are the bars and features that strategies will ask for; with none there is no feature
    engine. `history` holds the stored 1m bars of earlier days that warm it up.

    The strategies are those of `config`, of the types in `strategy_types` (default: the ones in
    trading.strategies). The portfolio is built from the run's fills; `fills_db` is the file in
    the run's storage namespace that keeps them, and without it nothing is kept. A `portfolio`
    that is passed in replaces it. A backtest reads back only the fills of its own `run_id`, so
    it starts empty; passing the `run_id` of an earlier run restarts that run. Paper and live
    read back every fill of their mode (decision 114).

    `option_type_of` says whether an instrument is a CE or a PE, and a run with strategies needs
    it (decision 112): what is passed, or else what `instrument_data` says of each instrument.

    `instrument_data` is what intents are resolved against; without it none is. A backtest
    replays bars, so it also takes `first_bar_end`, the end of a contract's first 1m bar of a
    day: only a contract that has traded by then may be chosen (card D-1).

    A `simulator` section of the configuration adds the simulated broker (card P5-4). It needs
    `instrument_data`, the cost file it names and the run's own portfolio.

    A `risk` section adds the risk engine (card P5-2), which needs `instrument_data`. Paper and
    live do not start without every limit in it.
    """
    check_profile(config, confirm_live=confirm_live)
    if config.mode is not Mode.BACKTEST:
        _check_reference_data(config, wall_clock)
        if config.mode is not Mode.RECORD:  # a record run places no orders
            _check_limits(config)
        raise ProfileError(f"{config.mode} is not implemented yet")
    if config.feed.name != REPLAY_FEED:
        raise ProfileError(f"not implemented: a backtest takes only feed '{REPLAY_FEED}'")
    try:
        calendar = load_calendar(Path(config.calendar_dir))
    except CalendarError as error:
        raise ProfileError(f"{config.mode} cannot start: {error}") from None
    if source is None:
        given = fake_ticks(_TOY_TICKS) if ticks is None else ticks
        source = tick_events(given)
        instruments = tuple(dict.fromkeys(t.instrument_id for t in given))
    elif ticks is not None or not instruments:
        raise ProfileError("a replay source takes the instruments to subscribe, and no ticks")
    strategies = _load_strategies(config, strategy_types, frozenset(instruments))
    if option_type_of is None and instrument_data is not None:
        option_type_of = _option_types(instrument_data)
    if strategies and option_type_of is None:
        raise ProfileError(
            f"{config.mode} cannot start: a run with strategies needs option_type_of, or "
            "instrument data"
        )
    if fills_db is not None and portfolio is not None:
        raise ProfileError("a portfolio that is passed in takes no fills_db")
    resolver_for = None
    if instrument_data is not None:
        if first_bar_end is None:
            raise ProfileError("a backtest with instrument data needs first_bar_end")
        resolver_for = _resolver_for(
            config, calendar, instrument_data, first_bar_end, strategies, frozenset(instruments)
        )
    simulation = None
    if config.simulator is not None:
        simulation = _simulation(config, config.simulator, instrument_data, portfolio)
    risk = None
    if config.risk is not None:
        if instrument_data is None:
            raise ProfileError(f"{config.mode} cannot start: the risk engine needs instrument data")
        risk = _Risk(config.risk, instrument_data)
    needs = (*needs, *(need for strategy in strategies for need in strategy.needs))
    try:
        registry = FeatureRegistry(needs) if needs else None
    except FeatureError as error:
        raise ProfileError(f"{config.mode} cannot start: {error}") from None
    if run_id is None:
        run_id = _new_run_id(config.mode)
    fill_store = None
    if fills_db is not None:
        per_run = config.mode is Mode.BACKTEST
        fill_store = SqliteFillStore(fills_db, config.mode, run_id, per_run=per_run)
    return Engine(
        run_id=run_id,
        log_file=log_file_path(config, run_id),
        source=source,
        instruments=instruments,
        notifier=FakeNotifier() if notifier is None else notifier,
        calendar=calendar,
        hub_settings=config.hub,
        journal_dir=journal_dir,
        resume_at=resume_at,
        registry=registry,
        warmup_bars=config.features.warmup_bars,
        history=history,
        history_dataset=history_dataset,
        strategies=strategies,
        portfolio=portfolio,
        fill_store=fill_store,
        # Without strategies nothing asks.
        option_type_of=_no_option_type if option_type_of is None else option_type_of,
        resolver_for=resolver_for,
        simulation=simulation,
        risk=risk,
    )


def _check_limits(config: RunConfig) -> None:
    missing = (config.risk or RiskConfig()).missing_limits()
    if missing:
        raise ProfileError(
            f"{config.mode} cannot start: risk limits are not set: {', '.join(missing)}"
        )


def _simulation(
    config: RunConfig,
    settings: SimulatorConfig,
    data: InstrumentSnapshot | None,
    portfolio: PortfolioView | None,
) -> _Simulation:
    refuse = f"{config.mode} cannot start:"
    if data is None:
        raise ProfileError(f"{refuse} a simulated broker needs instrument data")
    if portfolio is not None:
        raise ProfileError(f"{refuse} a run with a simulated broker keeps its own portfolio")
    try:
        costs = load_costs(Path(settings.costs_file))
    except CostError as error:
        raise ProfileError(f"{refuse} {error}") from None
    settings_of_spots = {} if config.resolver is None else config.resolver.spot_instruments
    spots = {name: InstrumentId(spot) for name, spot in settings_of_spots.items()}
    return _Simulation(settings, costs, data, spots)


def _resolver_for(
    config: RunConfig,
    calendar: Calendar,
    data: InstrumentSnapshot,
    first_bar_end: FirstBarEnd,
    strategies: Sequence[PluginStrategy[Any]],
    instruments: frozenset[InstrumentId],
) -> Callable[[MarketDataView], ContractResolver]:
    """Refuse a run that could never resolve a strategy's entry, then say how to build the
    resolver once there is a hub.
    """
    refuse = f"{config.mode} cannot start:"
    settings = config.resolver
    if settings is None:
        raise ProfileError(f"{refuse} intents are resolved, and there is no resolver section")
    policy = config.lot_size_policy
    for strategy in strategies:
        for underlying in strategy.underlyings():
            spot = settings.spot_instruments.get(underlying)
            if spot is None:
                raise ProfileError(f"{refuse} {underlying} has no entry in spot_instruments")
            if spot not in instruments:
                raise ProfileError(
                    f"{refuse} the spot instrument of {underlying} is not among the "
                    "instruments of this run"
                )
            if policy is not None and underlying not in policy.values:
                raise ProfileError(f"{refuse} the lot size policy has no lot for {underlying}")
    master = SnapshotInstrumentMaster(data)
    return lambda market: Resolver(
        master=master,
        calendar=calendar,
        market=market,
        candidates=TradedStrikes(master, first_bar_end),
        settings=settings,
        records=data.records,
        fixed_lots=None if policy is None else policy.values,
    )


def _load_strategies(
    config: RunConfig, types: StrategyTypes | None, instruments: frozenset[InstrumentId]
) -> Sequence[PluginStrategy[Any]]:
    if not config.strategies:
        return ()
    try:
        strategies = load(config.strategies, discover() if types is None else types)
    except StrategyError as error:
        raise ProfileError(f"{config.mode} cannot start: {error}") from None
    for strategy in strategies:
        if any(need.instrument not in instruments for need in strategy.needs):
            raise ProfileError(
                f"{config.mode} cannot start: strategy {strategy.id} needs an instrument that "
                "is not among the instruments of this run"
            )
    return strategies


def _option_types(data: InstrumentSnapshot) -> OptionTypeOf:
    """From the run's instrument data, so it still answers for a contract that has expired."""
    known = {record.instrument_id: record.opt_type for record in data.records}

    def option_type_of(instrument_id: InstrumentId) -> OptionType | None:
        if instrument_id not in known:
            raise InstrumentError("the instrument is not in this run's instrument data")
        return known[instrument_id]

    return option_type_of


def _no_option_type(_instrument: InstrumentId) -> OptionType | None:
    raise InstrumentError("this run has no instrument data, so no option type is known")


def _check_reference_data(config: RunConfig, wall_clock: Clock | None) -> None:
    """The calendar and the instrument snapshot a run would stand on."""
    try:
        calendar = load_calendar(Path(config.calendar_dir))
    except CalendarError as error:
        raise ProfileError(f"{config.mode} cannot start: {error}") from None
    store = SqliteInstrumentStore(Path(config.storage.reference_db), read_only=True)
    with _real_clock() as real:
        clock = wall_clock or real
        check_calendar_coverage(config.mode, calendar.provenance, clock)
        try:
            check_snapshot_freshness(config.mode, calendar, store.latest_taken_at, clock)
        except StorageError as error:
            raise ProfileError(f"{config.mode} cannot start: {error}") from None


@contextmanager
def _real_clock() -> Iterator[Clock]:
    """The system time, for what must not follow a simulated clock."""
    loop = asyncio.new_event_loop()
    try:
        yield RealClock(loop, lambda *_: None, lambda: False, lambda: None)
    finally:
        loop.close()


def _new_run_id(mode: Mode) -> str:
    # A run id carries the real start time in every profile, so it cannot come from the SimClock.
    with _real_clock() as wall:
        return make_run_id(mode, wall)
