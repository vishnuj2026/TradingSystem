"""Append-only audit log of logins, renewals and failures (spec 5.18).

A line holds a time, a broker name and one of the events below. There is no free text, so no
secret can reach it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from trading.core.types import BrokerName


class AuditEvent(StrEnum):
    LOGIN = "login"
    RENEWED = "renewed"
    LOGIN_FAILED = "login_failed"
    OPERATOR_NEEDED = "operator_needed"
    REJECTED = "rejected"
    EXPIRED = "expired"
    LOGOUT = "logout"


class AuditLog:
    """One JSON object per line, times in UTC."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def record(self, ts: datetime, broker: BrokerName, event: AuditEvent) -> None:
        """Raises OSError if the line cannot be written."""
        line = json.dumps(
            {"ts": ts.astimezone(UTC).isoformat(), "broker": broker, "event": event.value}
        )
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as file:
            file.write(line + "\n")
