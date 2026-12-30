"""Run-profile guard tests (task card P0-3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from trading.app.profiles import ProfileError, check_profile, storage_namespace
from trading.core.config import RunConfig
from trading.core.types import Mode

SIMULATED = {"name": "simulated"}
REAL = {"name": "zerodha", "trading_credentials": "zerodha_trading"}
STRATEGY = {"id": "s1", "type": "toy"}


def config(mode: str, **fields: object) -> RunConfig:
    return RunConfig.model_validate({"mode": mode, "feed": {"name": "replay"}, **fields})


@pytest.mark.parametrize(
    ("mode", "fields"),
    [
        ("backtest", {"broker": SIMULATED, "strategies": [STRATEGY]}),
        ("paper", {"broker": SIMULATED, "strategies": [STRATEGY]}),
        ("paper", {"feed": {"name": "zerodha", "data_credentials": "zerodha_data"}}),
        ("record", {"feed": {"name": "zerodha", "data_credentials": "zerodha_data"}}),
    ],
)
def test_good_configs_pass(mode: str, fields: dict[str, object]) -> None:
    check_profile(config(mode, **fields))


def test_live_needs_the_confirm_flag() -> None:
    live = config("live", broker=REAL)
    with pytest.raises(ProfileError, match="confirm"):
        check_profile(live)
    with pytest.raises(ProfileError):
        check_profile(live, confirm_live=False)
    check_profile(live, confirm_live=True)


@pytest.mark.parametrize("mode", ["backtest", "paper"])
@pytest.mark.parametrize(
    "broker",
    [
        {"name": "zerodha"},
        {"name": "Simulated"},
        {"name": "simulated", "trading_credentials": "zerodha_trading"},
        REAL,
    ],
)
def test_backtest_and_paper_reject_real_brokers_and_trading_credentials(
    mode: str, broker: dict[str, str]
) -> None:
    with pytest.raises(ProfileError):
        check_profile(config(mode, broker=broker), confirm_live=True)


@pytest.mark.parametrize(
    "fields",
    [{"strategies": [STRATEGY]}, {"broker": SIMULATED}, {"broker": REAL}],
)
def test_record_rejects_strategies_and_order_brokers(fields: dict[str, object]) -> None:
    with pytest.raises(ProfileError):
        check_profile(config("record", **fields))


@pytest.mark.parametrize("mode", ["backtest", "paper", "live", "record"])
@pytest.mark.parametrize("root", ["data/live", "data\\Paper", "data/backtest/x", "data/../x", ""])
def test_a_storage_root_that_could_overlap_another_profile_is_rejected(
    mode: str, root: str
) -> None:
    with pytest.raises(ProfileError, match="storage root"):
        check_profile(config(mode, storage={"root": root}), confirm_live=True)


def test_each_profile_has_its_own_storage_namespace() -> None:
    namespaces = {mode: storage_namespace(config(mode.value), "run-1") for mode in Mode}
    assert namespaces == {
        Mode.BACKTEST: Path("data/backtest/run-1"),
        Mode.PAPER: Path("data/paper"),
        Mode.LIVE: Path("data/live"),
        Mode.RECORD: Path("data/record"),
    }


@pytest.mark.parametrize("run_id", ["", "..", "a/b", "a\\b", "C:"])
def test_a_run_id_cannot_leave_the_namespace(run_id: str) -> None:
    with pytest.raises(ProfileError):
        storage_namespace(config("backtest"), run_id)


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"broker": SIMULATED},
        {"broker": {"name": "Simulated"}},
        {"broker": {"name": " simulated "}},
    ],
)
def test_live_needs_a_real_broker(fields: dict[str, object]) -> None:
    with pytest.raises(ProfileError, match="real broker"):
        check_profile(config("live", **fields), confirm_live=True)
