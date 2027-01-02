"""The operator's tool that clears the kill switch (card P5-2, decision 116). Made-up data."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.types import Mode
from trading.storage.sqlite import KillRecord, SqliteFillStore
from trading.tools.clear_kill_switch import CONFIRMATION, run

NOW = datetime(2026, 1, 6, 16, 0, tzinfo=EXCHANGE_TZ)
RECORD = KillRecord(datetime(2026, 1, 6, 10, 0, tzinfo=EXCHANGE_TZ), "made-up reason", "operator")


class Terminal:
    def __init__(self, typed: str = CONFIRMATION, interactive: bool = True) -> None:
        self.typed = typed
        self.lines: list[str] = []
        self.asked = 0
        self._interactive = interactive

    def interactive(self) -> bool:
        return self._interactive

    def show(self, line: str) -> None:
        self.lines.append(line)

    def ask(self, prompt: str) -> str:
        self.asked += 1
        return self.typed


def store(path: Path, run_id: str = "r", per_run: bool = False) -> SqliteFillStore:
    return SqliteFillStore(path, Mode.PAPER, run_id, per_run=per_run)


def clear(path: Path, terminal: Terminal, *more: str) -> int:
    argv = ["--db", str(path), "--mode", "paper", "--by", "made-up name"]
    argv += ["--reason", "made-up why", *more]
    clock = SimClock(NOW, lambda *_: None, lambda: False, lambda: None)
    return run(argv, terminal=terminal, clock=clock)


def test_it_shows_the_record_clears_it_and_keeps_who_and_why(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    store(path).set_kill(RECORD)
    terminal = Terminal()
    assert clear(path, terminal) == 0
    shown = "\n".join(terminal.lines)
    assert "made-up reason" in shown and "operator" in shown and "2026-01-06 10:00" in shown
    assert store(path).kill_record() is None
    [kept] = store(path).kill_clears()
    assert (kept.cleared_by, kept.reason, kept.cleared_at) == ("made-up name", "made-up why", NOW)
    assert kept.record == RECORD


@pytest.mark.parametrize("typed", ["", "y", "yes", "clear "])
def test_without_the_typed_confirmation_it_stays_on(tmp_path: Path, typed: str) -> None:
    path = tmp_path / "fills.sqlite"
    store(path).set_kill(RECORD)
    assert clear(path, Terminal(typed)) == 1
    assert store(path).kill_record() == RECORD
    assert store(path).kill_clears() == ()


def test_without_a_terminal_it_asks_nothing_and_stays_on(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    store(path).set_kill(RECORD)
    terminal = Terminal(interactive=False)
    assert clear(path, terminal) == 2
    assert terminal.asked == 0
    assert store(path).kill_record() == RECORD


def test_a_switch_that_is_off_is_said_to_be_off(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    store(path).set_kill(RECORD)
    terminal = Terminal()
    assert clear(path, terminal, "--run-id", "another") == 1  # that run's switch is off
    assert terminal.asked == 0
    assert store(path).kill_record() == RECORD


def test_a_missing_database_is_refused_and_not_created(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    assert clear(path, Terminal()) == 2
    assert not path.exists()


def test_an_unreadable_database_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    path.write_bytes(b"not a database" * 100)
    assert clear(path, Terminal()) == 2


@pytest.mark.parametrize("name", ["--by", "--reason"])
def test_who_and_why_may_not_be_empty(tmp_path: Path, name: str) -> None:
    path = tmp_path / "fills.sqlite"
    store(path).set_kill(RECORD)
    assert clear(path, Terminal(), name, "  ") == 2
    assert store(path).kill_record() == RECORD


def test_it_also_clears_a_kept_reduce_only(tmp_path: Path) -> None:
    path = tmp_path / "fills.sqlite"
    store(path).set_reduce_only("made-up fault", NOW)
    terminal = Terminal()
    assert clear(path, terminal) == 0
    assert "made-up fault" in "\n".join(terminal.lines)
    assert store(path).reduce_only_reason() is None
    [kept] = store(path).kill_clears()
    assert kept.record.triggered_by == "reduce_only"
