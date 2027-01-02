"""The kill switch (task card P5-2). Everything is made up."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import pytest

from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.events import Event, KillSwitchTriggered, SystemAlert
from trading.core.types import Mode, Severity
from trading.execution.killswitch import KillSwitch, MemoryRiskState
from trading.storage.sqlite import KillRecord, SqliteFillStore, StorageError

NOW = datetime(2026, 1, 6, 10, 0, tzinfo=EXCHANGE_TZ)


def clock() -> SimClock:
    return SimClock(NOW, lambda *_: None, lambda: False, lambda: None)


def switch(state: MemoryRiskState | SqliteFillStore, events: list[Event]) -> KillSwitch:
    return KillSwitch(clock(), state, events.append)


def test_it_starts_off() -> None:
    assert not switch(MemoryRiskState(), []).on


def test_a_trigger_is_published_once_and_the_first_reason_is_kept() -> None:
    events: list[Event] = []
    kill = switch(MemoryRiskState(), events)
    kill.trigger("first", "operator")
    kill.trigger("second", "max_loss")
    assert kill.on
    assert events == [KillSwitchTriggered(ts=NOW, reason="first", triggered_by="operator")]
    assert kill.record == KillRecord(NOW, "first", "operator")


def test_it_stays_on_across_a_restart_until_it_is_cleared(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"

    def store() -> SqliteFillStore:
        return SqliteFillStore(path, Mode.PAPER, "any", per_run=False)

    switch(store(), []).trigger("made up", "operator")
    events: list[Event] = []
    restarted = switch(store(), events)
    assert restarted.on
    assert events == []  # reading it is not a new trigger
    restarted.clear("operator")
    assert not restarted.on
    assert not switch(store(), []).on


class Unwritable(MemoryRiskState):
    def set_kill(self, record: KillRecord) -> None:
        raise StorageError("made up")

    def clear_kill(self) -> None:
        raise StorageError("made up")


def test_it_is_on_even_when_it_cannot_be_saved() -> None:
    events: list[Event] = []
    kill = switch(Unwritable(), events)
    kill.trigger("made up", "operator")
    assert kill.on
    assert isinstance(events[0], KillSwitchTriggered)
    [alert] = [e for e in events if isinstance(e, SystemAlert)]
    assert alert.severity is Severity.CRITICAL


def test_a_clear_that_cannot_be_saved_leaves_it_on() -> None:
    kill = switch(Unwritable(), [])
    kill.trigger("made up", "operator")
    with pytest.raises(StorageError):
        kill.clear("operator")
    assert kill.on


class Unreadable(MemoryRiskState):
    def kill_record(self) -> KillRecord | None:
        raise StorageError("made up")


def test_a_state_that_cannot_be_read_is_an_error_not_off() -> None:
    kill = switch(Unreadable(), [])
    with pytest.raises(StorageError):
        _ = kill.on


def test_memory_of_intents_is_bounded() -> None:
    state = MemoryRiskState(intents=2)
    names: Sequence[str] = ("a", "b", "c")
    for name in names:
        assert state.add_intent(name, NOW)
    assert not state.has_intent("a")
    assert state.has_intent("c")
    assert not state.add_intent("c", NOW)
