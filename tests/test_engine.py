"""Composition root, command line and log file tests (task card P0-7). All data is fake."""

from __future__ import annotations

import io
import json
import logging
import subprocess
import sys
import threading
from collections.abc import Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests import test_simulated_broker as sim
from tests.test_parquet import SPOT, record
from trading.app import cli
from trading.app.engine import Engine, RunStatus, build_engine, log_file_path
from trading.app.fakes import FAKE_INSTRUMENT, FAKE_START, FakeNotifier, fake_ticks
from trading.app.profiles import ProfileError, storage_namespace
from trading.core.bus import InProcessEventBus
from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.config import RiskConfig, RunConfig, load_config
from trading.core.events import (
    BarEvent,
    Event,
    FeatureEvent,
    FeatureValue,
    FillEvent,
    KillSwitchTriggered,
    OrderIntent,
    OrderUpdate,
    ResolutionReject,
    ResolvedOrder,
    SystemAlert,
    TickEvent,
)
from trading.core.interfaces import Context
from trading.core.log_setup import configure_logging
from trading.core.models import InstrumentRecord, InstrumentSnapshot, StoredBar
from trading.core.types import (
    AtmOffset,
    BarDataset,
    BrokerName,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    Mode,
    Need,
    OptionType,
    Severity,
    Side,
    StrategyId,
    Timeframe,
    cash_id,
    feature_key,
)
from trading.execution.tags import order_tag
from trading.storage.parquet import ParquetMarketDataStore
from trading.storage.sqlite import SqliteInstrumentStore
from trading.strategies.base import PluginStrategy, StrategyParams

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config" / "example-backtest.yaml"
RUN_ID = "live-20261230T034500Z-0badf00d"
FAKE = "FAKEq7Zk2mP9xVb4"


def config(mode: str = "backtest", **changes: Any) -> RunConfig:
    data: dict[str, Any] = {"mode": mode, "feed": {"name": "replay"}}
    if mode in ("backtest", "paper"):
        data["broker"] = {"name": "simulated"}
    if mode == "live":
        data["broker"] = {"name": "zerodha"}
    data.update(changes)
    return RunConfig.model_validate(data)


CALENDARS = str(ROOT / "config" / "calendars")
TODAY = datetime(2026, 12, 30, 9, 30, tzinfo=EXCHANGE_TZ)


def saved_snapshot(folder: Path, taken_at: datetime) -> str:
    """A reference database with one made-up index."""
    path = folder / "reference.sqlite"
    record = InstrumentRecord(
        instrument_id=cash_id("NSE", "MADEUP"),
        kind=InstrumentKind.IDX,
        exchange="NSE",
        underlying="MADEUP",
        expiry=None,
        strike=None,
        opt_type=None,
        isin=None,
        lot_size=1,
        tick_size=Decimal("0.05"),
        valid_from=taken_at.astimezone(EXCHANGE_TZ).date(),
        valid_to=None,
        brokers=(),
    )
    SqliteInstrumentStore(path).save([record], taken_at)
    return str(path)


def wall_clock(year: int = 2026) -> SimClock:
    """A fixed 'today', so the calendar guards do not depend on the real date."""
    now = TODAY.replace(year=year)
    return SimClock(now, lambda *_: None, lambda: False, lambda: None)


def at(seconds: float) -> datetime:
    return FAKE_START + timedelta(seconds=seconds)


def build(notifier: FakeNotifier | None = None, ticks: int = 12) -> Engine:
    return build_engine(config(), notifier=notifier, ticks=fake_ticks(ticks))


def boom(event: Event | None = None) -> None:
    raise RuntimeError(FAKE)


def recorded(engine: Engine, kind: type[Event]) -> list[Event]:
    return [event for event in engine.journal.events if isinstance(event, kind)]


@pytest.fixture
def clean_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(sys, "unraisablehook", sys.unraisablehook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    yield
    logging.captureWarnings(False)
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers[:] = handlers
    root.setLevel(level)


# --- Subscriptions ----------------------------------------------------------------------


def test_every_subscription_of_the_composition_root_states_its_critical_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[tuple[str, str, object]] = []
    original = InProcessEventBus.subscribe

    def subscribe(self: InProcessEventBus, event_type: Any, handler: Any, **given: Any) -> None:
        made.append((event_type.__name__, handler.__qualname__, given.get("critical", "DEFAULT")))
        original(self, event_type, handler, **given)

    monkeypatch.setattr(InProcessEventBus, "subscribe", subscribe)
    engine = build()
    engine.start()
    assert made == [
        ("KillSwitchTriggered", "Engine._on_kill_switch", True),
        ("Event", "FakeJournal.record", True),
        ("TickEvent", "MarketDataHub.on_tick", True),
        ("FillEvent", "Portfolio.on_fill", True),
        ("TickEvent", "Portfolio.on_tick", True),
        ("BarEvent", "Portfolio.on_bar", True),
        ("TickEvent", "ToyStrategy.on_tick", False),
    ]


# --- The toy loop -----------------------------------------------------------------------


def test_ticks_pass_through_the_bus_and_a_timer_fires_at_its_simulated_time() -> None:
    engine = build(ticks=12)
    engine.start()
    assert engine.status is RunStatus.FINISHED
    assert recorded(engine, TickEvent) == fake_ticks(12)
    assert engine.strategy.ticks_seen == 12
    assert engine.strategy.last_tick_ts == at(11)
    assert [(e.ts, type(e)) for e in recorded(engine, SystemAlert)] == [
        (at(5), SystemAlert),
        (at(10), SystemAlert),
    ]
    # A timer due at the time of a tick runs before that tick.
    events = list(engine.journal.events)
    assert [type(e).__name__ for e in events if e.ts == at(5)] == ["SystemAlert", "TickEvent"]
    assert engine.clock.now() == at(11)


def test_the_hub_turns_the_replayed_ticks_into_bars() -> None:
    engine = build(ticks=130)  # 09:15:00 to 09:17:09
    engine.start()
    minute = Timeframe("1m")
    assert [bar.end_ts for bar in engine.hub.bars(FAKE_INSTRUMENT, minute, 10)] == [
        at(60),
        at(120),
    ]
    assert recorded(engine, BarEvent) == list(engine.hub.bars(FAKE_INSTRUMENT, minute, 10))
    assert engine.hub.latest(FAKE_INSTRUMENT) == fake_ticks(130)[-1]


def test_a_timer_that_keeps_registering_for_now_raises_after_1000_firings() -> None:
    engine = build()
    fired = 0

    def again() -> None:
        nonlocal fired
        fired += 1
        engine.clock.call_at(engine.clock.now(), again)

    engine.clock.call_at(at(1), again)
    with pytest.raises(RuntimeError, match="1000 timers"):
        engine.start()
    assert fired == 1001
    assert engine.status is RunStatus.FAILED


def test_one_off_timers_for_now_fire_normally_even_after_the_last_tick() -> None:
    engine = build(ticks=3)
    seen: list[datetime] = []

    def on_tick(tick: TickEvent) -> None:
        engine.clock.call_at(tick.ts, lambda: seen.append(engine.clock.now()))

    engine.bus.subscribe(TickEvent, on_tick)
    engine.start()
    assert seen == [at(0), at(1), at(2)]
    assert engine.status is RunStatus.FINISHED


def test_many_timers_at_many_times_are_not_taken_for_a_loop() -> None:
    engine = build_engine(config(), ticks=[fake_ticks(1)[0], fake_ticks(1500)[-1]])
    fired: list[datetime] = []
    for second in range(1, 1201):
        engine.clock.call_at(at(second), lambda: fired.append(engine.clock.now()))
    engine.start()
    assert len(fired) == 1200
    assert engine.status is RunStatus.FINISHED


# --- Faults and the kill switch ---------------------------------------------------------


def test_the_fault_callback_reaches_the_notifier_without_any_bus_dispatch() -> None:
    notifier = FakeNotifier()
    engine = build(notifier)
    engine.bus.report_critical_failure("test source", RuntimeError(FAKE), FAKE_START)
    (message,) = notifier.messages
    assert "test source" in message
    assert FAKE not in message
    assert engine.status is RunStatus.FAILED


@pytest.mark.parametrize("trigger", ["handler", "timer"])
def test_a_critical_fault_in_a_backtest_ends_it_failed_without_reset(
    trigger: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    resets: list[object] = []
    monkeypatch.setattr(
        InProcessEventBus, "reset_fault", lambda self, source: resets.append(source)
    )
    notifier = FakeNotifier()
    engine = build(notifier)
    if trigger == "handler":
        engine.bus.subscribe(TickEvent, boom, critical=True)
    else:
        engine.clock.call_at(at(0), boom, critical=True)
    engine.start()
    assert engine.status is RunStatus.FAILED
    assert len(notifier.messages) == 1
    assert len(recorded(engine, TickEvent)) <= 1  # no further ticks are accepted
    assert resets == []


def test_the_engine_tells_the_notifier_once_per_failing_source() -> None:
    notifier = FakeNotifier()
    engine = build(notifier)
    for _ in range(3):
        engine.bus.report_critical_failure("one", RuntimeError(), FAKE_START)
    engine.bus.report_critical_failure("two", RuntimeError(), FAKE_START)
    assert len(notifier.messages) == 2


def test_a_failing_notifier_is_logged_and_the_engine_still_stops(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Broken(FakeNotifier):
        def notify(self, message: str) -> None:
            raise RuntimeError("no network")

    engine = build(Broken())
    engine.bus.subscribe(TickEvent, boom, critical=True)
    engine.start()
    assert engine.status is RunStatus.FAILED
    assert any("notifier failed" in r.getMessage() for r in caplog.records)


def test_a_critical_timer_whose_failure_reporter_raises_stops_the_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_report(*args: object) -> None:
        raise RuntimeError("the reporter broke")

    monkeypatch.setattr(InProcessEventBus, "report_critical_failure", broken_report)
    notifier = FakeNotifier()
    engine = build(notifier)
    engine.clock.call_at(at(2), boom, critical=True)
    engine.start()
    assert engine.status is RunStatus.FAILED
    assert len(notifier.messages) == 1
    assert engine.strategy.ticks_seen == 2


def test_a_failing_non_critical_handler_does_not_stop_the_run() -> None:
    notifier = FakeNotifier()
    engine = build(notifier)
    engine.bus.subscribe(TickEvent, boom, critical=False)
    engine.start()
    assert engine.status is RunStatus.FINISHED
    assert list(notifier.messages) == []


@pytest.mark.parametrize("how", ["method", "event"])
def test_kill_stops_accepting_events(how: str, caplog: pytest.LogCaptureFixture) -> None:
    engine = build()

    def on_tick(tick: TickEvent) -> None:
        if tick.ts != at(3):
            return
        if how == "method":
            engine.kill()
        else:
            engine.bus.publish(
                KillSwitchTriggered(ts=tick.ts, reason="test", triggered_by="operator")
            )

    engine.bus.subscribe(TickEvent, on_tick)
    engine.start()
    assert engine.status is RunStatus.KILLED
    assert len(recorded(engine, TickEvent)) == 4
    assert any(r.levelno == logging.CRITICAL for r in caplog.records)


def test_kill_tells_the_owner_once_and_still_logs(caplog: pytest.LogCaptureFixture) -> None:
    notifier = FakeNotifier()
    engine = build(notifier)
    engine.kill("first")
    engine.kill("second")
    (message,) = notifier.messages
    assert "kill switch" in message and "first" in message
    logged = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
    assert any("first" in m for m in logged) and any("second" in m for m in logged)


def test_a_kill_switch_event_tells_the_owner_once() -> None:
    notifier = FakeNotifier()
    engine = build(notifier)

    def on_tick(tick: TickEvent) -> None:
        for _ in range(2):
            engine.bus.publish(
                KillSwitchTriggered(ts=tick.ts, reason="max loss", triggered_by="max_loss")
            )

    engine.bus.subscribe(TickEvent, on_tick)
    engine.start()
    (message,) = notifier.messages
    assert "max loss" in message
    assert engine.status is RunStatus.KILLED


def test_a_kill_after_a_fault_is_also_told() -> None:
    notifier = FakeNotifier()
    engine = build(notifier)
    engine.bus.report_critical_failure("one", RuntimeError(), FAKE_START)
    engine.kill()
    assert len(notifier.messages) == 2
    assert engine.status is RunStatus.FAILED


def test_a_failing_notifier_does_not_stop_the_kill(caplog: pytest.LogCaptureFixture) -> None:
    class Broken(FakeNotifier):
        def notify(self, message: str) -> None:
            raise RuntimeError("no network")

    engine = build(Broken())
    engine.bus.subscribe(TickEvent, lambda tick: engine.kill())
    engine.start()  # does not raise
    assert engine.status is RunStatus.KILLED
    assert engine.strategy.ticks_seen == 1
    assert any("notifier failed" in r.getMessage() for r in caplog.records)


def test_stop_ends_the_run_early_and_kill_afterwards_is_remembered() -> None:
    engine = build()
    engine.bus.subscribe(TickEvent, lambda tick: engine.stop())
    engine.start()
    assert engine.status is RunStatus.STOPPED
    assert engine.strategy.ticks_seen == 1
    engine.kill()
    assert engine.status is RunStatus.KILLED


def test_an_engine_starts_only_once_and_not_after_a_kill() -> None:
    engine = build()
    engine.start()
    with pytest.raises(RuntimeError):
        engine.start()
    killed = build()
    killed.kill()
    with pytest.raises(RuntimeError):
        killed.start()
    assert killed.strategy.ticks_seen == 0


# --- Profiles ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "confirm", "reason"),
    [
        ("paper", False, "risk limits are not set"),
        ("record", False, "not implemented"),
        ("live", False, "confirm flag"),
        ("live", True, "risk limits are not set"),
    ],
)
def test_other_profiles_refuse_to_start_and_build_nothing(
    mode: str, confirm: bool, reason: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    database = saved_snapshot(tmp_path, TODAY.replace(hour=8, minute=45))

    def must_not_run(*args: object, **kwargs: object) -> None:
        raise AssertionError("something was built")

    monkeypatch.setattr(InProcessEventBus, "__init__", must_not_run)
    with pytest.raises(ProfileError, match=reason):
        build_engine(
            config(mode, calendar_dir=CALENDARS, storage={"reference_db": database}),
            confirm_live=confirm,
            wall_clock=wall_clock(),
        )


@pytest.mark.parametrize("mode", ["paper", "record", "live"])
def test_a_stale_snapshot_is_refused_at_startup(mode: str, tmp_path: Path) -> None:
    database = saved_snapshot(tmp_path, TODAY - timedelta(days=1))
    run = config(mode, calendar_dir=CALENDARS, storage={"reference_db": database})
    with pytest.raises(ProfileError, match="2026-12-29"):
        build_engine(run, confirm_live=True, wall_clock=wall_clock())


def test_an_unreadable_reference_database_is_refused(tmp_path: Path) -> None:
    database = tmp_path / "reference.sqlite"
    database.write_bytes(b"not a database " * 100)
    run = config("record", calendar_dir=CALENDARS, storage={"reference_db": str(database)})
    with pytest.raises(ProfileError, match="cannot read"):
        build_engine(run, wall_clock=wall_clock())


@pytest.mark.parametrize("mode", ["paper", "live"])
def test_paper_and_live_refuse_a_calendar_that_is_running_out(mode: str) -> None:
    run = config(mode, calendar_dir=str(ROOT / "config" / "calendars"))
    with pytest.raises(ProfileError, match="sessions-NSE.yaml"):
        build_engine(run, confirm_live=True, wall_clock=wall_clock(2027))


@pytest.mark.parametrize("mode", ["paper", "live"])
def test_paper_and_live_refuse_an_unreadable_calendar(mode: str, tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match="no calendar files"):
        build_engine(config(mode, calendar_dir=str(tmp_path)), confirm_live=True)


def test_a_backtest_with_anything_but_fake_components_is_refused() -> None:
    with pytest.raises(ProfileError, match="not implemented"):
        build_engine(config(feed={"name": "zerodha"}))


def test_a_strategy_of_an_unknown_type_is_refused_at_startup() -> None:
    with pytest.raises(ProfileError, match="unknown strategy type"):
        build_engine(config(strategies=[{"id": "s1", "type": "madeup"}]))


def test_the_profile_guard_still_applies_to_a_backtest() -> None:
    with pytest.raises(ProfileError, match="only allows"):
        build_engine(config(broker={"name": "zerodha"}))


# --- The log file -----------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["backtest", "paper"])
def test_backtest_and_paper_get_no_log_file(mode: str) -> None:
    assert log_file_path(config(mode), RUN_ID) is None


def test_a_backtest_engine_has_a_run_id_and_no_log_file() -> None:
    engine = build()
    assert engine.run_id.startswith("backtest-")
    assert engine.log_file is None


@pytest.mark.parametrize("mode", ["live", "record"])
def test_live_and_record_log_to_a_redacted_file_in_the_run_storage_folder(
    mode: str, tmp_path: Path, clean_logging: None
) -> None:
    run = config(mode, storage={"root": str(tmp_path / "data")})
    path = log_file_path(run, RUN_ID)
    assert path == storage_namespace(run, RUN_ID) / f"{RUN_ID}.log"
    out = io.StringIO()
    clock = build().clock
    for _ in range(2):  # configuring again must not duplicate lines
        configure_logging(
            run_id=RUN_ID, mode=Mode(mode), clock=clock, stream=out, log_file=path
        )
    log = logging.getLogger("trading.test")
    log.info("access_token=%s", FAKE, extra={"api_key": FAKE})
    try:
        raise RuntimeError(FAKE)
    except RuntimeError:
        log.exception("failed")
    text = path.read_text(encoding="utf-8")
    assert FAKE not in text
    assert text == out.getvalue()
    assert [json.loads(line)["run_id"] for line in text.splitlines()] == [RUN_ID, RUN_ID]


# --- Command line -----------------------------------------------------------------------


def test_the_command_runs_the_example_backtest() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "trading", "--config", str(EXAMPLE)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    last = json.loads(result.stderr.splitlines()[-1])
    assert (last["mode"], last["status"]) == ("backtest", "FINISHED")


def test_the_example_config_is_a_backtest_with_fake_components() -> None:
    build_engine(load_config(EXAMPLE))


@pytest.mark.parametrize("trigger", ["handler", "timer"])
def test_the_command_exits_non_zero_after_a_critical_failure(
    trigger: str,
    monkeypatch: pytest.MonkeyPatch,
    clean_logging: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def sabotaged(run: RunConfig, *, confirm_live: bool = False) -> Engine:
        engine = build_engine(run, confirm_live=confirm_live)
        if trigger == "handler":
            engine.bus.subscribe(TickEvent, boom, critical=True)
        else:
            engine.clock.call_at(at(1), boom, critical=True)
        return engine

    monkeypatch.setattr(cli, "build_engine", sabotaged)
    assert cli.main(["--config", str(EXAMPLE)]) == 1
    assert FAKE not in capsys.readouterr().err


def test_the_command_exits_non_zero_if_the_driver_raises(
    monkeypatch: pytest.MonkeyPatch, clean_logging: None, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(self: Engine) -> None:
        raise RuntimeError(FAKE)

    monkeypatch.setattr(Engine, "start", broken)
    assert cli.main(["--config", str(EXAMPLE)]) == 1
    assert FAKE not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "flags"),
    [
        ("mode: paper\nfeed: {name: replay}\n", []),
        ("mode: live\nfeed: {name: replay}\nbroker: {name: zerodha}\n", []),
        ("mode: live\nfeed: {name: replay}\nbroker: {name: zerodha}\n", ["--confirm-live"]),
        ("mode: record\nfeed: {name: replay}\n", []),
        ("mode: nonsense\n", []),
    ],
)
def test_the_command_refuses_and_writes_nothing(
    text: str,
    flags: Sequence[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    assert cli.main(["--config", str(path), *flags]) == 2
    assert "cannot start" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == [path]


def test_heartbeats_are_informational() -> None:
    engine = build()
    engine.start()
    assert {e.severity for e in engine.journal.events if isinstance(e, SystemAlert)} == {
        Severity.INFO
    }


# --- The order at start: stored history, journal, warm-up, feed (card P3-4) ------------------

SESSIONS = """
kind: sessions
version: "1"
exchange: NSE
covers: {from: 2031-01-01, to: 2031-12-31}
weekend: [saturday, sunday]
regular: {open: "09:15", close: "15:30"}
holidays: []
special_sessions:
  - {date: 2031-01-02, kind: muhurat, open: "18:00", close: "19:00"}
"""
WED, MUHURAT_DAY, FRI, MON = (date(2031, 1, d) for d in (1, 2, 3, 6))
ID = SPOT.instrument_id
M1, M5 = Timeframe("1m"), Timeframe("5m")
NEEDS = (Need(ID, M1, ("sma(3)",)), Need(ID, M5, ("sma(2)",)))
FAST, SLOW = feature_key(ID, M1, "sma(3)"), feature_key(ID, M5, "sma(2)")


def moment(day: date, hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=EXCHANGE_TZ)


def stored_day(day: date, count: int, first: datetime) -> list[StoredBar]:
    out = []
    for n in range(count):
        close = Decimal(20000 + day.day * 10 + n % 31)
        start = first + timedelta(minutes=n)
        end = start + timedelta(minutes=1)
        bar = BarEvent(
            ts=end, instrument_id=ID, timeframe=M1, open=close, high=close + 3, low=close - 2,
            close=close, volume=0, start_ts=start, end_ts=end, source=BrokerName("alpha"),
        )
        out.append(StoredBar(bar, frozenset({BrokerName("alpha")})))
    return out


def history_store(tmp_path: Path) -> ParquetMarketDataStore:
    store = ParquetMarketDataStore(tmp_path / "market")
    instruments = {ID: record("SPOT", kind=InstrumentKind.IDX)}
    for day, count, opens in (
        (WED, 375, moment(WED, 9, 15)),
        (MUHURAT_DAY, 60, moment(MUHURAT_DAY, 18, 0)),
        (FRI, 375, moment(FRI, 9, 15)),
    ):
        bars = stored_day(day, count, opens)
        store.write_bars(BarDataset.BROKER_HISTORY, day, bars, instruments)
    return store


def minute_ticks(first: datetime, minutes: int) -> list[TickEvent]:
    out = []
    for n in range(minutes):
        ts = first + timedelta(minutes=n, seconds=10)
        price = Decimal(20500 + n % 13)
        out.append(
            TickEvent(
                ts=ts, instrument_id=ID, price=price, volume_delta=1, recv_ts=ts,
                source=BrokerName("replay"),
            )
        )
    return out


def with_features(
    tmp_path: Path,
    ticks: list[TickEvent],
    *,
    warmup: int = 100,
    needs: Sequence[Need] = NEEDS,
    **more: Any,
) -> tuple[Engine, list[FeatureEvent]]:
    folder = tmp_path / "calendars"
    folder.mkdir(exist_ok=True)
    (folder / "sessions-NSE.yaml").write_text(SESSIONS, encoding="utf-8")
    settings = config(calendar_dir=str(folder), features={"warmup_bars": warmup})
    built = build_engine(settings, ticks=ticks, needs=needs, **more)
    events: list[FeatureEvent] = []
    built.bus.subscribe(FeatureEvent, events.append, critical=False)
    return built, events


def test_stored_history_has_the_features_ready_at_the_first_bar_of_the_day(
    tmp_path: Path,
) -> None:
    engine, events = with_features(
        tmp_path, minute_ticks(moment(MON, 9, 15), 7), history=history_store(tmp_path)
    )
    engine.start()
    assert engine.status is RunStatus.FINISHED
    first = events[0]
    assert (first.bar.timeframe, first.bar.start_ts) == (M1, moment(MON, 9, 15))
    assert first.ready[FAST] and first.values[FAST]["bars_since_gap"] > 0
    [slow] = [e for e in events if e.bar.timeframe == M5]
    friday_close = engine.hub.bars(ID, M5, 2)[0].close
    assert slow.ready[SLOW]
    assert slow.values[SLOW]["value"] == (friday_close + slow.bar.close) / 2
    # 100 bars of 5m reach back past the Muhurat day, which is in no warm-up.
    days = {b.start_ts.astimezone(EXCHANGE_TZ).date() for b in engine.hub.bars(ID, M5, 500)}
    assert days == {WED, FRI, MON}


def test_startup_logs_the_days_read_and_the_bars_found_per_series(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine, _ = with_features(
        tmp_path, minute_ticks(moment(MON, 9, 15), 2), history=history_store(tmp_path)
    )
    with caplog.at_level(logging.INFO):
        engine.start()
    [line] = [r.getMessage() for r in caplog.records if "stored history" in r.getMessage()]
    # Three days are read: the Muhurat day is read and gives nothing.
    assert line.startswith("stored history: 3 day(s) read; bars found: ")
    assert sorted(line.split(": ", 2)[2].split(", ")) == [f"{ID} 1m 750", f"{ID} 5m 150"]


def test_without_stored_history_nothing_is_ready_at_the_start(tmp_path: Path) -> None:
    engine, events = with_features(tmp_path, minute_ticks(moment(MON, 9, 15), 7))
    engine.start()
    assert events and not any(any(e.ready.values()) for e in events)


def test_a_warm_up_longer_than_the_hub_keeps_refuses_startup(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match="closed_bars"):
        with_features(tmp_path, minute_ticks(moment(MON, 9, 15), 2), warmup=501)


@pytest.mark.parametrize(
    "need", [Need(ID, M5, ("surprise(3)",)), Need(ID, Timeframe("1w"), ("sma(3)",))]
)
def test_a_need_that_cannot_be_met_refuses_startup(tmp_path: Path, need: Need) -> None:
    with pytest.raises(ProfileError):
        with_features(tmp_path, minute_ticks(moment(MON, 9, 15), 2), needs=(need,))


def test_a_restart_mid_day_marks_the_first_bar_after_the_hole(tmp_path: Path) -> None:
    store = history_store(tmp_path)
    journal = tmp_path / "journal"
    journal.mkdir()
    first, _ = with_features(
        tmp_path, minute_ticks(moment(MON, 9, 15), 26), history=store, journal_dir=journal
    )
    first.start()
    back = moment(MON, 9, 47)
    second, events = with_features(
        tmp_path,
        minute_ticks(back, 15),
        history=store,
        journal_dir=journal,
        resume_at=back,
    )
    second.start()
    assert all(all(e.ready.values()) for e in events)
    for timeframe, key in ((M1, FAST), (M5, SLOW)):
        since = [e.values[key]["bars_since_gap"] for e in events if e.bar.timeframe == timeframe]
        assert len(since) >= 2 and since == list(range(len(since)))


# --- the resolver in the engine (card P5-1) ---

NIFTY = cash_id("NSE", "NIFTY50")
EXPIRY = date(2026, 1, 6)
DAY = date(2026, 1, 5)
RESOLVER = {
    "spot_instruments": {"NIFTY": "NSE:NIFTY50"},
    "next_expiry_below_days": 0,
    "spot_max_age_seconds": 120,
}


class Buyer(PluginStrategy[StrategyParams]):
    """Asks for the ATM call on every 1m bar of the index."""

    type_name = "buyer"
    params_model = StrategyParams

    def build_needs(self, params: StrategyParams) -> Sequence[Need]:
        return (Need(NIFTY, Timeframe("1m"), ("sma(2)",)),)

    def underlyings(self) -> Sequence[str]:
        return ("NIFTY",)

    def on_bar(
        self, bar: BarEvent, features: Mapping[str, Mapping[str, FeatureValue]], ctx: Context
    ) -> Sequence[OrderIntent]:
        spec = InstrumentSpec(
            underlying="NIFTY",
            kind=InstrumentKind.OPT,
            expiry_rule="weekly_nearest",
            strike_rule=AtmOffset(0),
            opt_type=OptionType.CE,
        )
        return (self.entry(bar, Side.BUY, spec, 2),)


def option_data() -> InstrumentSnapshot:
    records = [record("NSE:NIFTY50", "NIFTY", InstrumentKind.IDX)]
    records += [
        record(
            f"NFO:NIFTY:{strike}CE", "NIFTY", InstrumentKind.OPT, expiry=EXPIRY,
            strike=str(strike), opt=OptionType.CE, exchange="NFO",
        )
        for strike in (20450, 20500, 20550)
    ]
    known = tuple(replace(r, valid_from=date(2025, 1, 1)) for r in records)
    return InstrumentSnapshot("made-up", moment(DAY, 8, 0), known)


def resolving(
    data: InstrumentSnapshot | None, *, day: date = DAY, kind: str = "buyer", **changes: Any
) -> Engine:
    """An engine with one strategy on made-up ticks of the index."""
    more: dict[str, Any] = {}
    for name in ("fills_db", "option_type_of", "run_id"):
        if name in changes:
            more[name] = changes.pop(name)
    settings: dict[str, Any] = {
        "calendar_dir": CALENDARS,
        "strategies": [{"id": "b1", "type": kind}],
        "resolver": RESOLVER,
        "features": {"warmup_bars": 2},  # no stored history here
        **changes,
    }
    ticks = [replace(t, instrument_id=NIFTY) for t in minute_ticks(moment(day, 10, 0), 6)]
    return build_engine(
        config(**settings),
        ticks=ticks,
        strategy_types={"buyer": Buyer, "seller": Seller},
        instrument_data=data,
        first_bar_end=lambda _instrument, on: moment(on, 9, 16),
        **more,
    )


def test_an_intent_is_resolved_and_published() -> None:
    engine = resolving(option_data())
    engine.start()
    assert engine.status is RunStatus.FINISHED
    assert recorded(engine, ResolutionReject) == []
    orders = [e for e in recorded(engine, ResolvedOrder) if isinstance(e, ResolvedOrder)]
    assert len(orders) == len(recorded(engine, OrderIntent)) > 0
    assert {o.instrument_id for o in orders} == {InstrumentId("NFO:NIFTY:20500CE")}
    assert {(o.quantity, o.lot_size) for o in orders} == {(2, 1)}


def test_the_run_can_state_the_lot_size() -> None:
    policy = {"policy": "fixed", "values": {"NIFTY": 65}}
    engine = resolving(option_data(), lot_size_policy=policy)
    engine.start()
    orders = [e for e in recorded(engine, ResolvedOrder) if isinstance(e, ResolvedOrder)]
    assert {(o.quantity, o.lot_size) for o in orders} == {(130, 65)}


def test_without_instrument_data_nothing_is_resolved() -> None:
    engine = resolving(None, resolver=None, option_type_of=lambda _: None)
    engine.start()
    assert recorded(engine, OrderIntent) != []
    assert recorded(engine, ResolvedOrder) == recorded(engine, ResolutionReject) == []


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"resolver": None}, "resolver"),
        ({"resolver": {**RESOLVER, "spot_instruments": {"BANKNIFTY": "NSE:NIFTY50"}}}, "NIFTY"),
        (
            {"resolver": {**RESOLVER, "spot_instruments": {"NIFTY": "NSE:OTHER"}}},
            "not among the instruments",
        ),
        ({"lot_size_policy": {"policy": "fixed", "values": {"SENSEX": 20}}}, "lot size"),
    ],
)
def test_a_run_that_could_not_resolve_is_refused_at_startup(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(ProfileError, match=message):
        resolving(option_data(), **changes)


def test_instrument_data_needs_the_first_bar_ends() -> None:
    with pytest.raises(ProfileError, match="first_bar_end"):
        build_engine(config(calendar_dir=CALENDARS, resolver=RESOLVER),
                     instrument_data=option_data())


# --- the portfolio in the engine (card P5-5) ---

HELD = InstrumentId("NFO:NIFTY:20500CE")


class Seller(PluginStrategy[StrategyParams]):
    """Sells whatever it holds, and remembers what it was told the holding is."""

    type_name = "seller"
    params_model = StrategyParams
    seen: list[tuple[InstrumentId, OptionType | None, int]]

    def build_needs(self, params: StrategyParams) -> Sequence[Need]:
        self.seen = []
        return (Need(NIFTY, Timeframe("1m"), ("sma(2)",)),)

    def underlyings(self) -> Sequence[str]:
        return ("NIFTY",)

    def on_bar(
        self, bar: BarEvent, features: Mapping[str, Mapping[str, FeatureValue]], ctx: Context
    ) -> Sequence[OrderIntent]:
        out = []
        for held in ctx.portfolio.positions(self.id):
            self.seen.append(
                (held.instrument_id, ctx.option_type(held.instrument_id), held.quantity)
            )
            out.append(self.exit(bar, held.instrument_id, Side.SELL, held.quantity))
        return out


def bought(day: date) -> FillEvent:
    return FillEvent(
        ts=moment(day, 10, 0), fill_id="made-up-1", order_id="o", intent_id="i",
        strategy_id=StrategyId("b1"), broker=BrokerName("simulated"), instrument_id=HELD,
        side=Side.BUY, quantity=1, price=Decimal(100),
    )


def seen_by(engine: Engine) -> list[tuple[InstrumentId, OptionType | None, int]]:
    strategy = engine.runners[0].strategy
    assert isinstance(strategy, Seller)
    return strategy.seen


def test_after_a_fill_the_strategy_sees_the_position_and_can_exit_it() -> None:
    engine = resolving(option_data(), kind="seller")
    engine.bus.publish(bought(DAY))
    engine.start()
    assert engine.status is RunStatus.FINISHED
    assert seen_by(engine)[0] == (HELD, OptionType.CE, 1)
    orders = [e for e in recorded(engine, ResolvedOrder) if isinstance(e, ResolvedOrder)]
    assert (orders[0].instrument_id, orders[0].quantity) == (HELD, 1)
    assert orders[0].intent.side is Side.SELL


def test_a_restart_finds_the_position_and_flags_one_left_from_an_earlier_day(
    tmp_path: Path,
) -> None:
    path = tmp_path / "fills.sqlite"
    first = resolving(option_data(), kind="seller", fills_db=path)
    first.bus.publish(bought(DAY))
    first.start()
    run = first.run_id  # a backtest is restarted under its own run_id (decision 114)
    same_day = resolving(option_data(), kind="seller", fills_db=path, run_id=run)
    assert same_day.run_id == run
    same_day.start()
    assert seen_by(same_day)[0] == (HELD, OptionType.CE, 1)
    assert not [m for m in warnings(same_day) if "earlier day" in m]
    next_day = resolving(
        option_data(), kind="seller", fills_db=path, run_id=run, day=date(2026, 1, 6)
    )
    next_day.start()
    assert seen_by(next_day)[0] == (HELD, OptionType.CE, 1)
    assert [m for m in warnings(next_day) if "earlier day" in m]


def test_two_backtests_on_one_store_do_not_share_positions(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    first = resolving(option_data(), kind="seller", fills_db=path)
    first.bus.publish(bought(DAY))
    first.start()
    assert seen_by(first)[0] == (HELD, OptionType.CE, 1)
    second = resolving(option_data(), kind="seller", fills_db=path)
    second.start()
    assert second.run_id != first.run_id
    assert second.status is RunStatus.FINISHED and seen_by(second) == []


def warnings(engine: Engine) -> list[str]:
    return [
        e.message
        for e in recorded(engine, SystemAlert)
        if isinstance(e, SystemAlert) and e.severity is Severity.WARNING
    ]


def test_the_lookup_of_the_run_is_used_when_it_gives_one() -> None:
    engine = resolving(option_data(), kind="seller", option_type_of=lambda _: OptionType.PE)
    engine.bus.publish(bought(DAY))
    engine.start()
    assert seen_by(engine)[0] == (HELD, OptionType.PE, 1)


def test_a_run_with_strategies_and_no_lookup_is_refused() -> None:
    with pytest.raises(ProfileError, match="option_type"):
        resolving(None, resolver=None)


# --- the order manager in the engine (card P5-3) ---

RISK = {"daily_loss_action": "lockout_day", "safety_net_time": "15:20", "flatten_on_kill": True}


def trading(
    bars: Sequence[BarEvent],
    *,
    on_spot: Mapping[datetime, Any] | None = None,
    notifier: FakeNotifier | None = None,
    **kwargs: Any,
) -> Engine:
    """A backtest with a simulator and the risk engine. The CE is bought as the first spot bar
    closes, and `on_spot` runs at the end of the spot bar that starts at its key.
    """

    def source(wanted: AbstractSet[InstrumentId]) -> Iterator[tuple[datetime, BarEvent]]:
        return iter([(b.end_ts, b) for b in bars])

    engine = build_engine(
        sim.engine_config().model_copy(update={"risk": RiskConfig.model_validate(RISK)}),
        source=source,
        instruments=(sim.SPOT, sim.CE, sim.PE),
        instrument_data=sim.SNAPSHOT,
        first_bar_end=lambda _i, _d: None,
        notifier=notifier,
        **kwargs,
    )
    done: set[datetime] = set()

    def place(event: BarEvent) -> None:
        if event.instrument_id != sim.SPOT:
            return
        if not done:
            engine.bus.publish(bought_ce(engine, event.end_ts))
            done.add(event.start_ts)
        action = (on_spot or {}).get(event.start_ts)
        if action is not None:
            action(engine)

    engine.bus.subscribe(BarEvent, place, critical=False)
    engine.start()
    return engine


def bought_ce(engine: Engine, ts: datetime) -> ResolvedOrder:
    intent = OrderIntent(
        ts=ts, intent_id="made-up-entry", strategy_id=StrategyId("s"), side=Side.BUY, lots=1,
        spec=InstrumentSpec(
            underlying="NIFTY", kind=InstrumentKind.OPT, opt_type=OptionType.CE,
            expiry_rule="weekly_nearest", strike_rule=AtmOffset(0),
        ),
    )
    return ResolvedOrder(
        ts=engine.clock.now(), intent=intent, instrument_id=sim.CE, quantity=sim.LOT,
        lot_size=sim.LOT, client_tag=order_tag(intent.intent_id),
    )


def session_bars(*starts: datetime) -> list[BarEvent]:
    return [b for start in starts for b in sim.minute(start, "100")]


def fills(engine: Engine) -> list[tuple[Side, int]]:
    return [(e.side, e.quantity) for e in recorded(engine, FillEvent) if isinstance(e, FillEvent)]


MORNING = (sim.at(9, 15), sim.at(9, 16), sim.at(9, 17))
LATE = (sim.at(15, 19), sim.at(15, 20), sim.at(15, 21))


def test_an_order_goes_through_risk_to_the_simulator_and_fills() -> None:
    engine = trading(session_bars(*MORNING))

    assert engine.status is RunStatus.FINISHED
    assert fills(engine) == [(Side.BUY, sim.LOT)]
    assert engine.portfolio is not None
    assert [p.quantity for p in engine.portfolio.positions()] == [sim.LOT]
    assert engine.oms is not None and engine.oms.working() == ()


def test_the_safety_net_closes_what_is_held() -> None:
    engine = trading(session_bars(*MORNING, *LATE))

    assert engine.status is RunStatus.FINISHED
    assert fills(engine) == [(Side.BUY, sim.LOT), (Side.SELL, sim.LOT)]
    assert engine.portfolio is not None and engine.portfolio.positions() == ()


def test_a_kill_cancels_flattens_and_the_run_goes_on_to_the_end() -> None:
    notifier = FakeNotifier()
    engine = trading(
        session_bars(*MORNING, sim.at(9, 18), sim.at(9, 19)),
        on_spot={sim.at(9, 17): lambda e: e.kill("made up")},
        notifier=notifier,
    )

    assert engine.status is RunStatus.KILLED
    assert fills(engine) == [(Side.BUY, sim.LOT), (Side.SELL, sim.LOT)]
    assert engine.clock.now() >= sim.at(9, 20)
    assert len(notifier.messages) == 1


def test_a_failed_feature_engine_flattens_at_once() -> None:
    engine = trading(
        session_bars(*MORNING, sim.at(9, 18), sim.at(9, 19)),
        on_spot={sim.at(9, 17): lambda e: e._on_features_failed("made up")},
    )

    assert fills(engine) == [(Side.BUY, sim.LOT), (Side.SELL, sim.LOT)]


def test_the_same_day_twice_gives_the_same_orders_and_fills() -> None:
    def one_run() -> list[Event]:
        engine = trading(session_bars(*MORNING, *LATE))
        return recorded(engine, OrderUpdate) + recorded(engine, FillEvent)

    first = one_run()
    assert len(first) > 2 and first == one_run()


def test_a_restart_keeps_the_position_and_sends_nothing_again(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    trading(session_bars(*MORNING), fills_db=path, run_id="r1")

    again = trading(session_bars(sim.at(9, 18), sim.at(9, 19)), fills_db=path, run_id="r1")

    assert again.status is RunStatus.FINISHED
    assert fills(again) == []  # the same intent has been approved before
    assert again.portfolio is not None
    assert [p.quantity for p in again.portfolio.positions()] == [sim.LOT]
