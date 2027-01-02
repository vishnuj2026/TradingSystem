"""Strategies in the engine (task card P4-1): context, readiness, delivery, isolation, resume.
All data and strategies are made up.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.test_engine import (
    FAKE,
    ID,
    M1,
    M5,
    MON,
    SESSIONS,
    config,
    history_store,
    minute_ticks,
    moment,
    recorded,
)
from trading.app.engine import Engine, RunStatus, build_engine
from trading.app.fakes import EmptyPortfolio, FakeNotifier
from trading.app.profiles import ProfileError
from trading.core.bus import InProcessEventBus
from trading.core.events import (
    BarEvent,
    FeatureValue,
    FillEvent,
    OrderIntent,
    SystemAlert,
    TickEvent,
)
from trading.core.interfaces import Context, InstrumentError
from trading.core.models import Position
from trading.core.types import (
    AtmOffset,
    BrokerName,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    Need,
    OptionType,
    Severity,
    Side,
    StrategyId,
    Timeframe,
    feature_key,
)
from trading.features.library.sma import Sma
from trading.strategies.base import PluginStrategy, StrategyParams

CE = InstrumentId("NFO:MADEUP:CE")
PE = InstrumentId("NFO:MADEUP:PE")


class Params(StrategyParams):
    instrument: str = ID
    timeframe: str = "5m"
    feature: str = "sma(2)"
    emit: str = ""  # what on_bar returns
    fail_in: str = ""  # the callback that raises


class Probe(PluginStrategy[Params]):
    type_name = "probe"
    params_model = Params

    def __init__(self, strategy_id: StrategyId, params: Params) -> None:
        super().__init__(strategy_id, params)
        self.calls: list[str] = []
        self.gaps: list[FeatureValue] = []
        self.seen: dict[str, Any] = {}
        self.hook: Callable[[Context], None] | None = None

    def build_needs(self, params: Params) -> Sequence[Need]:
        instrument = InstrumentId(params.instrument)
        needs = [Need(instrument, M1, ("sma(3)",))]
        needs.append(Need(instrument, Timeframe(params.timeframe), (params.feature,)))
        return tuple(needs)

    def _called(self, name: str) -> None:
        self.calls.append(name)
        if self.params.fail_in == name:
            raise RuntimeError(FAKE)

    def on_start(self, ctx: Context) -> None:
        self._called("start")

    def on_bar(
        self, bar: BarEvent, features: Mapping[str, Mapping[str, FeatureValue]], ctx: Context
    ) -> Sequence[OrderIntent]:
        self._called("bar")
        label = "sma(3)" if bar.timeframe == M1 else self.params.feature
        own = features[feature_key(bar.instrument_id, bar.timeframe, label)]
        self.gaps.append(own["bars_since_gap"])
        if self.hook is not None:
            self.hook(ctx)
        if bar.timeframe != M5:
            return ()
        one = self.exit(bar, CE, Side.SELL, 1)
        two = self.exit(bar, PE, Side.SELL, 1)
        foreign = OrderIntent(
            ts=bar.end_ts, intent_id="x", strategy_id=StrategyId("other"), side=Side.SELL,
            lots=1, instrument_id=CE,
        )
        def buy(opt_type: OptionType, steps: int = 0) -> OrderIntent:
            spec = InstrumentSpec(
                underlying="MADEUP", kind=InstrumentKind.OPT, opt_type=opt_type,
                expiry_rule="weekly_nearest", strike_rule=AtmOffset(steps),
            )
            return self.entry(bar, Side.BUY, spec, 1)

        wanted: dict[str, Sequence[Any]] = {
            "": (),
            "straddle": (buy(OptionType.CE), buy(OptionType.PE)),
            "spread": (buy(OptionType.PE), buy(OptionType.PE, -2)),
            "identical": (buy(OptionType.PE), buy(OptionType.PE)),
            "exits": (one, two),
            "foreign": (one, foreign),
            "twice": (one, one),
            "junk": (one, "not an intent"),
        }
        return wanted[self.params.emit]

    def on_tick(self, tick: TickEvent, ctx: Context) -> Sequence[OrderIntent]:
        self._called("tick")
        return ()

    def on_fill(self, fill: FillEvent, ctx: Context) -> None:
        self._called("fill")
        self.seen["fill"] = fill.strategy_id

    def on_resume(self, ctx: Context) -> None:
        self._called("resume")

    def on_stop(self, ctx: Context) -> None:
        self._called("stop")


def run_of(
    tmp_path: Path,
    strategies: Sequence[Mapping[str, Any]] = ({},),
    *,
    ticks: list[TickEvent] | None = None,
    history: bool = True,
    warmup: int = 100,
    **more: Any,
) -> Engine:
    folder = tmp_path / "calendars"
    folder.mkdir(exist_ok=True)
    (folder / "sessions-NSE.yaml").write_text(SESSIONS, encoding="utf-8")
    entries = [
        {"id": f"s{n}", "type": "probe", "params": dict(params)}
        for n, params in enumerate(strategies, 1)
    ]
    settings = config(
        calendar_dir=str(folder), features={"warmup_bars": warmup}, strategies=entries
    )
    if history:
        more["history"] = history_store(tmp_path)
    more.setdefault("option_type_of", lambda _: None)  # a run with strategies needs a lookup
    return build_engine(
        settings,
        ticks=minute_ticks(moment(MON, 9, 15), 16) if ticks is None else ticks,
        strategy_types={"probe": Probe},
        **more,
    )


def probe(engine: Engine, number: int = 0) -> Probe:
    strategy = engine.runners[number].strategy
    assert isinstance(strategy, Probe)
    return strategy


def alerts(engine: Engine) -> list[str]:
    found = []
    for event in recorded(engine, SystemAlert):
        assert isinstance(event, SystemAlert)
        if event.severity is Severity.CRITICAL:
            found.append(event.message)
    return found


def intents(engine: Engine) -> list[OrderIntent]:
    return [e for e in recorded(engine, OrderIntent) if isinstance(e, OrderIntent)]


def fill(strategy_id: str) -> FillEvent:
    return FillEvent(
        ts=moment(MON, 9, 15), fill_id=f"f-{strategy_id}", order_id="o", intent_id="i",
        strategy_id=StrategyId(strategy_id), broker=BrokerName("replay"), instrument_id=CE,
        side=Side.BUY, quantity=1, price=Decimal(1),
    )


# --- Delivery and readiness -------------------------------------------------------------


def test_start_comes_first_and_stop_last_once_each(tmp_path: Path) -> None:
    engine = run_of(tmp_path)
    engine.start()
    calls = probe(engine).calls
    assert engine.status is RunStatus.FINISHED
    assert calls[0] == "start" and calls[-1] == "stop"
    assert calls.count("start") == calls.count("stop") == 1
    # 15 closed 1m bars and 3 closed 5m bars, and the ticks between them.
    assert calls.count("bar") == 18 and calls.count("tick") == 16


def test_nothing_reaches_a_strategy_before_its_features_are_ready(tmp_path: Path) -> None:
    engine = run_of(tmp_path, history=False)
    engine.start()
    assert probe(engine).calls == ["start", "stop"]


def test_a_tick_of_an_instrument_that_is_not_needed_is_not_delivered(tmp_path: Path) -> None:
    ticks = minute_ticks(moment(MON, 9, 15), 3)
    other = TickEvent(
        ts=ticks[-1].ts, instrument_id=InstrumentId("NSE:OTHER"), price=Decimal(1),
        volume_delta=0, recv_ts=ticks[-1].ts, source=BrokerName("replay"),
    )
    engine = run_of(tmp_path, ticks=[*ticks, other])
    engine.start()
    assert probe(engine).calls.count("tick") == 3


def test_the_context_gives_what_a_strategy_may_read_and_no_more(tmp_path: Path) -> None:
    asked: list[tuple[InstrumentId, StrategyId | None]] = []

    class Portfolio(EmptyPortfolio):
        def position(
            self, instrument_id: InstrumentId, strategy_id: StrategyId | None = None
        ) -> Position | None:
            asked.append((instrument_id, strategy_id))
            return None

    engine = run_of(
        tmp_path,
        portfolio=Portfolio(),
        option_type_of=lambda i: OptionType.CE if i == CE else None,
    )
    seen: dict[str, Any] = {}

    def look(ctx: Context) -> None:
        ctx.portfolio.position(CE)
        seen["ce"] = ctx.option_type(CE), ctx.option_type(ID)
        seen["now"] = ctx.now() == engine.clock.now()
        seen["bars"] = len(ctx.market.bars(ID, M5, 2))
        seen["writes"] = hasattr(ctx.market, "on_tick")
        seen["log"] = ctx.log.name
        seen["params"] = ctx.params["feature"]
        with pytest.raises(TypeError):
            ctx.params["feature"] = "x"  # type: ignore[index]
        with pytest.raises(ValueError):
            ctx.portfolio.positions(StrategyId("s2"))

    probe(engine).hook = look
    engine.start()
    assert engine.status is RunStatus.FINISHED
    assert seen == {
        "ce": (OptionType.CE, None), "now": True, "bars": 2, "writes": False,
        "log": "trading.strategies.s1", "params": "sma(2)",
    }
    assert set(asked) == {(CE, StrategyId("s1"))}


def test_an_unknown_instrument_has_no_option_type_and_disables_the_asker(tmp_path: Path) -> None:
    def unknown(instrument_id: InstrumentId) -> OptionType | None:
        raise InstrumentError("the instrument is not in the run's data")

    engine = run_of(tmp_path, option_type_of=unknown)
    failures: list[type[Exception]] = []

    def look(ctx: Context) -> None:
        try:
            ctx.option_type(CE)
        except InstrumentError:
            failures.append(InstrumentError)
            raise

    probe(engine).hook = look
    engine.start()
    assert failures == [InstrumentError] and engine.runners[0].disabled


def test_on_fill_gets_only_the_strategys_own_fills(tmp_path: Path) -> None:
    engine = run_of(tmp_path, ({}, {}))
    engine.bus.publish(fill("s2"))
    engine.bus.publish(fill("someone-else"))
    engine.start()
    assert "fill" not in probe(engine).calls
    assert probe(engine, 1).calls.count("fill") == 1
    assert probe(engine, 1).seen["fill"] == StrategyId("s2")


def test_every_strategy_subscription_is_not_critical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[tuple[str, str, object]] = []
    original = InProcessEventBus.subscribe

    def subscribe(self: InProcessEventBus, event_type: Any, handler: Any, **given: Any) -> None:
        name = getattr(handler, "__qualname__", type(handler).__name__)
        made.append((event_type.__name__, name, given.get("critical", "DEFAULT")))
        original(self, event_type, handler, **given)

    monkeypatch.setattr(InProcessEventBus, "subscribe", subscribe)
    run_of(tmp_path)
    assert made[-3:] == [
        ("FeatureEvent", "ReadinessGate", False),
        ("TickEvent", "StrategyRunner.on_tick", False),
        ("FillEvent", "StrategyRunner.on_fill", False),
    ]


# --- Intents ----------------------------------------------------------------------------


def test_intents_are_published_and_two_replays_give_the_same_ones(tmp_path: Path) -> None:
    runs = []
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        engine = run_of(tmp_path / name, ({"emit": "exits"}, {"emit": "exits"}))
        engine.start()
        assert engine.status is RunStatus.FINISHED
        runs.append(intents(engine))
    assert runs[0] == runs[1]
    ids = [i.intent_id for i in runs[0]]
    assert len(ids) == len(set(ids)) == 12  # 2 strategies, 3 bars of 5m, 2 exits each


@pytest.mark.parametrize("emit", ["straddle", "spread"])
def test_two_entries_on_one_side_of_different_specs_both_publish_the_same_ids_each_run(
    tmp_path: Path, emit: str
) -> None:
    runs = []
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        engine = run_of(tmp_path / name, ({"emit": emit},))
        engine.start()
        assert engine.status is RunStatus.FINISHED
        runs.append([i.intent_id for i in intents(engine)])
    assert runs[0] == runs[1]
    assert len(runs[0]) == len(set(runs[0])) == 6  # 3 bars of 5m, 2 entries each


@pytest.mark.parametrize("emit", ["foreign", "twice", "identical", "junk"])
def test_a_wrong_intent_disables_the_strategy_and_publishes_none_of_the_call(
    tmp_path: Path, emit: str
) -> None:
    engine = run_of(tmp_path, ({"emit": emit},))
    engine.start()
    assert engine.status is RunStatus.FAILED
    assert engine.runners[0].disabled and not intents(engine)
    assert len(alerts(engine)) == 1


# --- Isolation --------------------------------------------------------------------------


@pytest.mark.parametrize("callback", ["start", "bar", "tick", "fill", "stop"])
def test_a_broken_strategy_is_disabled_without_stopping_the_engine(
    tmp_path: Path, callback: str, caplog: pytest.LogCaptureFixture
) -> None:
    notifier = FakeNotifier()
    engine = run_of(tmp_path, ({"fail_in": callback}, {}), notifier=notifier)
    engine.bus.publish(fill("s1"))
    with caplog.at_level(logging.INFO):
        engine.start()
    broken, healthy = probe(engine), probe(engine, 1)
    assert broken.calls[-1] == callback and broken.calls.count(callback) == 1
    assert healthy.calls.count("bar") == 18 and healthy.calls[-1] == "stop"
    assert engine.status is RunStatus.FAILED  # the run reached its end and is marked
    assert len(engine.hub.bars(ID, M1, 500)) > 15
    [message] = alerts(engine)
    assert "s1" in message and FAKE not in message
    assert list(notifier.messages) == [message]
    assert all(FAKE not in r.getMessage() for r in caplog.records)


def test_a_failing_feature_stops_every_strategy_and_is_told_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notifier = FakeNotifier()
    engine = run_of(tmp_path, ({}, {}), notifier=notifier)
    original, broken = Sma.update, []

    def update(self: Sma, bar: BarEvent, deps: Any) -> Any:
        if bar.timeframe == M5 and bar.start_ts == moment(MON, 9, 20):
            broken.append([len(probe(engine).calls), len(probe(engine, 1).calls)])
            raise ArithmeticError("made up")
        return original(self, bar, deps)

    monkeypatch.setattr(Sma, "update", update)
    engine.start()
    assert engine.status is RunStatus.FAILED
    assert broken == [[len(probe(engine).calls), len(probe(engine, 1).calls)]]
    assert "stop" not in probe(engine).calls
    assert len(notifier.messages) == 1 and len(alerts(engine)) == 1


# --- Missing bars and resume ------------------------------------------------------------


def test_after_a_restart_a_strategy_sees_bars_since_gap_zero_on_the_first_bar(
    tmp_path: Path,
) -> None:
    journal = tmp_path / "journal"
    journal.mkdir()
    run_of(tmp_path, ticks=minute_ticks(moment(MON, 9, 15), 26), journal_dir=journal).start()
    back = moment(MON, 9, 47)
    second = run_of(tmp_path, ticks=minute_ticks(back, 15), journal_dir=journal, resume_at=back)
    second.start()
    assert probe(second).gaps[0] == 0


def test_on_resume_comes_once_before_the_first_bar_after_the_gates_reopen(
    tmp_path: Path,
) -> None:
    engine = run_of(tmp_path)
    mark: list[int] = []

    def reset(tick: TickEvent) -> None:
        if tick.ts == moment(MON, 9, 22, 10):
            mark.append(len(probe(engine).calls))
            engine.resume_strategies()

    engine.bus.subscribe(TickEvent, reset, critical=False)
    engine.start()
    calls = probe(engine).calls
    after = calls[mark[0]:]
    assert calls.count("resume") == 1
    # Nothing at all until every needed series has taken one more bar, then resume, then the bar.
    assert after[0] == "resume" and after[1] == "bar"
    assert engine.status is RunStatus.FINISHED


def test_a_failing_on_resume_disables_the_strategy(tmp_path: Path) -> None:
    engine = run_of(tmp_path, ({"fail_in": "resume"},))
    engine.bus.subscribe(
        TickEvent,
        lambda t: engine.resume_strategies() if t.ts == moment(MON, 9, 22, 10) else None,
        critical=False,
    )
    engine.start()
    assert engine.runners[0].disabled and probe(engine).calls[-1] == "resume"


# --- Startup refusals -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("params", "reason"),
    [
        ({"feature": "surprise(3)"}, "unknown feature"),
        ({"timeframe": "1w"}, "cannot build"),
        ({"instrument": "NSE:OTHER"}, "not among the instruments of this run"),
        ({"surprise": 1}, "extra_forbidden"),
    ],
)
def test_a_strategy_that_asks_for_something_unavailable_refuses_startup(
    tmp_path: Path, params: dict[str, Any], reason: str
) -> None:
    with pytest.raises(ProfileError, match=reason):
        run_of(tmp_path, (params,))


def test_a_warm_up_longer_than_the_hub_keeps_refuses_startup(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match="closed_bars"):
        run_of(tmp_path, warmup=501)
