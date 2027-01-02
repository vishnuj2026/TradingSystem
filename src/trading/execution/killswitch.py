"""The kill switch (spec 5.10, card P5-2): on until the operator clears it, across restarts.

It holds the state and says that it was triggered. Blocking orders is the risk engine's part;
cancelling open ones and flattening belong to the order manager, which hears
KillSwitchTriggered.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable
from datetime import date, datetime
from typing import Protocol

from trading.core.events import Event, KillSwitchTriggered, SystemAlert
from trading.core.interfaces import Clock
from trading.core.types import Severity
from trading.storage.sqlite import KillRecord, StorageError

_log = logging.getLogger(__name__)

_INTENTS = 100_000  # remembered in memory, for a run that keeps nothing


class RiskState(Protocol):
    """What the risk engine keeps across restarts. SqliteFillStore is one."""

    def kill_record(self) -> KillRecord | None: ...

    def set_kill(self, record: KillRecord) -> None: ...

    def clear_kill(self) -> None: ...

    def has_intent(self, intent_id: str) -> bool: ...

    def reduce_only_reason(self) -> str | None: ...

    def set_reduce_only(self, reason: str, ts: datetime) -> None: ...

    def lockouts(self, day: date) -> frozenset[str]: ...

    def add_lockout(self, day: date, strategy_id: str, ts: datetime) -> None: ...

    def add_intent(self, intent_id: str, ts: datetime) -> bool: ...


class MemoryRiskState:
    """For a run with no database: nothing survives it."""

    def __init__(self, intents: int = _INTENTS) -> None:
        self._record: KillRecord | None = None
        self._reduce_only: str | None = None
        self._intents: set[str] = set()
        self._oldest: deque[str] = deque()
        self._limit = intents
        self._day: date | None = None
        self._locked: frozenset[str] = frozenset()  # of self._day only

    def kill_record(self) -> KillRecord | None:
        return self._record

    def set_kill(self, record: KillRecord) -> None:
        self._record = record

    def clear_kill(self) -> None:
        self._record = None

    def reduce_only_reason(self) -> str | None:
        return self._reduce_only

    def set_reduce_only(self, reason: str, ts: datetime) -> None:
        self._reduce_only = self._reduce_only or reason

    def has_intent(self, intent_id: str) -> bool:
        return intent_id in self._intents

    def lockouts(self, day: date) -> frozenset[str]:
        return self._locked if day == self._day else frozenset()

    def add_lockout(self, day: date, strategy_id: str, ts: datetime) -> None:
        self._locked = self.lockouts(day) | {strategy_id}
        self._day = day

    def add_intent(self, intent_id: str, ts: datetime) -> bool:
        if intent_id in self._intents:
            return False
        self._intents.add(intent_id)
        self._oldest.append(intent_id)
        if len(self._oldest) > self._limit:
            self._intents.discard(self._oldest.popleft())
        return True


class KillSwitch:
    def __init__(self, clock: Clock, state: RiskState, emit: Callable[[Event], None]) -> None:
        self._clock = clock
        self._state = state
        self._emit = emit
        self._record: KillRecord | None = None
        self._read = False

    @property
    def record(self) -> KillRecord | None:
        """Read from the state the first time. A state that cannot be read raises: it is never
        taken to mean off.
        """
        if not self._read:
            self._record = self._state.kill_record()
            self._read = True
        return self._record

    @property
    def on(self) -> bool:
        return self.record is not None

    def trigger(self, reason: str, triggered_by: str) -> None:
        """The first reason is kept. It is on even if it cannot be saved."""
        try:
            if self.on:
                return
        except StorageError:
            _log.exception("the kill switch state cannot be read")
        now = self._clock.now()
        record = KillRecord(now, reason, triggered_by)
        self._record, self._read = record, True
        _log.critical("kill switch on: %s: %s", triggered_by, reason)
        self._emit(KillSwitchTriggered(ts=now, reason=reason, triggered_by=triggered_by))
        try:
            self._state.set_kill(record)
        except StorageError:
            _log.exception("the kill switch is on but not saved")
            self._emit(
                SystemAlert(
                    ts=now,
                    severity=Severity.CRITICAL,
                    message="the kill switch is on but not saved: a restart would not have it",
                    module=__name__,
                )
            )

    def clear(self, cleared_by: str) -> None:
        """For the operator only. If it cannot be saved it stays on, and this raises."""
        self._state.clear_kill()
        self._record, self._read = None, True
        _log.warning("kill switch cleared by %s", cleared_by)
