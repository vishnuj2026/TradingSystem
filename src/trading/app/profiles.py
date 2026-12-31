"""Run-profile guards (decision 15, spec sections 3.2 and 5.1).

The engine calls check_profile(), for paper and live check_calendar_coverage(), and for every
profile but backtest check_snapshot_freshness(), before it builds anything.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import datetime, time, timedelta
from pathlib import Path

from trading.core.calendar import CalendarError, FileCalendar, Provenance
from trading.core.clock import EXCHANGE_TZ
from trading.core.config import RunConfig
from trading.core.errors import SafeMessageError
from trading.core.interfaces import Clock
from trading.core.types import Mode

SIMULATED_BROKER = "simulated"
CALENDAR_DAYS_AHEAD = 60  # decisions 36 and 45
# IST. When the day's instrument list can be had (decision 57). UNVERIFIED: Zerodha's page says to
# fetch it "ideally at around 08:30 AM" (adapter-notes/zerodha.md).
SNAPSHOT_NOT_BEFORE = time(8, 30)

_PROFILE_NAMES = frozenset(mode.value for mode in Mode)
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


class ProfileError(SafeMessageError):
    """The config is not allowed for its profile."""


def check_profile(config: RunConfig, *, confirm_live: bool = False) -> None:
    """Raise ProfileError unless this config may start.

    `confirm_live` is the operator's explicit flag. It is not a config field, so a file alone
    can never start live.
    """
    _check_storage_root(config.storage.root)
    if config.lot_size_policy is not None and config.mode is not Mode.BACKTEST:
        raise ProfileError(f"{config.mode} refuses a lot size policy: it is for backtests only")
    broker = config.broker
    if config.mode is Mode.BACKTEST and (
        config.feed.data_credentials is not None
        or (broker is not None and broker.trading_credentials is not None)
    ):
        raise ProfileError("backtest loads no credentials")
    if config.mode is Mode.LIVE:
        if confirm_live is not True:
            raise ProfileError("live needs the explicit confirm flag")
        # Looser than the backtest rule on purpose: 'Simulated' must not pass as a real broker.
        if broker is None or broker.name.strip().lower() == SIMULATED_BROKER:
            raise ProfileError("live needs a real broker")
    elif config.mode is Mode.RECORD:
        if config.strategies:
            raise ProfileError("record takes no strategies")
        if broker is not None:
            raise ProfileError("record takes no order broker")
    elif broker is not None:  # backtest and paper
        if broker.name != SIMULATED_BROKER:
            raise ProfileError(f"{config.mode} only allows the '{SIMULATED_BROKER}' broker")
        if broker.trading_credentials is not None:
            raise ProfileError(f"{config.mode} must not refer to trading credentials")


def check_calendar_coverage(mode: Mode, files: Sequence[Provenance], clock: Clock) -> None:
    """Paper and live: every sessions file must cover today up to CALENDAR_DAYS_AHEAD days ahead.

    Today is the date in Asia/Kolkata. Backtest and record are not checked.
    """
    if mode not in (Mode.PAPER, Mode.LIVE):
        return
    today = clock.now().astimezone(EXCHANGE_TZ).date()
    needed = today + timedelta(days=CALENDAR_DAYS_AHEAD)
    sessions = [
        (f.file, f.covers_from, f.covers_to)
        for f in files
        if f.covers_from is not None and f.covers_to is not None
    ]
    if not sessions:
        raise ProfileError(f"{mode}: there is no sessions file in the calendar")
    short = [
        f"{name} covers {start} to {end}"
        for name, start, end in sessions
        if start > today or end < needed
    ]
    if short:
        raise ProfileError(
            f"{mode} needs the calendar from {today} to {needed}: {'; '.join(short)}"
        )


def check_snapshot_freshness(
    mode: Mode,
    calendar: FileCalendar,
    latest_taken_at: Callable[[], datetime | None],
    clock: Clock,
) -> None:
    """Paper, record and live: on a trading day the latest instrument snapshot must have been
    taken today (IST), at or after SNAPSHOT_NOT_BEFORE.

    A trading day is one with a session on any exchange of the calendar. Nothing is checked, or
    read, on another day. A day the calendar does not cover is refused. Backtest is not checked.
    """
    if mode is Mode.BACKTEST:
        return
    today = clock.now().astimezone(EXCHANGE_TZ).date()
    exchanges = [f.subject for f in calendar.provenance if f.covers_from is not None]
    if not exchanges:
        raise ProfileError(f"{mode}: there is no sessions file in the calendar")
    try:
        sessions = [calendar.session(exchange, today) for exchange in exchanges]
    except CalendarError as error:
        raise ProfileError(f"{mode} cannot tell if {today} is a trading day: {error}") from None
    if not any(sessions):
        return
    needed = f"{mode} needs an instrument snapshot taken on {today} at or after"
    needed = f"{needed} {SNAPSHOT_NOT_BEFORE:%H:%M} IST; run the login command"
    taken = latest_taken_at()
    if taken is None:
        raise ProfileError(f"{needed}. There is no instrument snapshot")
    local = taken.astimezone(EXCHANGE_TZ)
    if local.date() != today or local.time() < SNAPSHOT_NOT_BEFORE:
        raise ProfileError(f"{needed}. The latest was taken on {local:%Y-%m-%d %H:%M} IST")


def storage_namespace(config: RunConfig, run_id: str) -> Path:
    """The folder this run writes to: root/profile, and root/backtest/run_id for a backtest."""
    _check_storage_root(config.storage.root)
    if not _RUN_ID.fullmatch(run_id):
        raise ProfileError("run_id must be a plain folder name")
    base = Path(config.storage.root) / config.mode.value
    return base / run_id if config.mode is Mode.BACKTEST else base


def _check_storage_root(root: str) -> None:
    # A root naming a profile (data/live) would put one profile's files inside another's.
    parts = re.split(r"[\\/]", root.lower())
    if not root or ".." in parts or _PROFILE_NAMES.intersection(parts):
        raise ProfileError(
            "storage root must be set, without '..' or a folder named after a profile"
        )
