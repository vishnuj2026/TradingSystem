"""Composition root, command line and log file tests (task card P0-7). All data is fake."""

from __future__ import annotations

import io
import json
import logging
import subprocess
import sys
import threading
from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from trading.app import cli
from trading.app.engine import Engine, RunStatus, build_engine, log_file_path
from trading.app.fakes import FAKE_INSTRUMENT, FAKE_START, FakeNotifier, fake_ticks
from trading.app.profiles import ProfileError, storage_namespace
from trading.core.bus import InProcessEventBus
from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.config import RunConfig, load_config
from trading.core.events import (
    BarEvent,
    Event,
    KillSwitchTriggered,
    SystemAlert,
    TickEvent,
)
from trading.core.log_setup import configure_logging
from trading.core.models import InstrumentRecord
from trading.core.types import InstrumentKind, Mode, Severity, Timeframe, cash_id
from trading.storage.sqlite import SqliteInstrumentStore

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
        ("paper", False, "not implemented"),
        ("record", False, "not implemented"),
        ("live", False, "confirm flag"),
        ("live", True, "not implemented"),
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


@pytest.mark.parametrize(
    "changes",
    [
        {"feed": {"name": "zerodha"}},
        {"strategies": [{"id": "s1", "type": "supertrend"}]},
    ],
)
def test_a_backtest_with_anything_but_fake_components_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ProfileError, match="not implemented"):
        build_engine(config(**changes))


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
