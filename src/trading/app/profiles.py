"""Run-profile guards (decision 15, spec sections 3.2 and 5.1).

The engine calls check_profile() before it builds anything.
"""

from __future__ import annotations

import re
from pathlib import Path

from trading.core.config import RunConfig
from trading.core.errors import SafeMessageError
from trading.core.types import Mode

SIMULATED_BROKER = "simulated"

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
    broker = config.broker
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
