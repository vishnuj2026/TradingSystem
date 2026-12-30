"""Golden replay: the same input gives the same event sequence (task card P0-7, milestone M0)."""

from __future__ import annotations

from trading.app.engine import RunStatus, build_engine
from trading.app.fakes import fake_ticks
from trading.core.config import RunConfig
from trading.core.events import Event

CONFIG = RunConfig.model_validate(
    {"mode": "backtest", "feed": {"name": "replay"}, "broker": {"name": "simulated"}}
)


def replay() -> list[Event]:
    engine = build_engine(CONFIG, ticks=fake_ticks(60))
    engine.start()
    assert engine.status is RunStatus.FINISHED
    return list(engine.journal.events)


def test_the_same_input_gives_the_same_events() -> None:
    first = replay()
    assert first == replay()
    assert [type(e).__name__ for e in first].count("TickEvent") == 60
    assert [type(e).__name__ for e in first].count("SystemAlert") == 11
    assert [e.ts for e in first] == sorted(e.ts for e in first)
