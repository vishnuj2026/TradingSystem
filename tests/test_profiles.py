"""Run-profile guard tests (task cards P0-3 and P1-8)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest

from trading.app.profiles import (
    SNAPSHOT_NOT_BEFORE,
    ProfileError,
    check_calendar_coverage,
    check_profile,
    check_snapshot_freshness,
    storage_namespace,
)
from trading.core.calendar import load_calendar
from trading.core.clock import EXCHANGE_TZ, SimClock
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


# --- Calendar coverage (P1-8) -----------------------------------------------------------

# Both FAKE sessions files cover up to 31 December 2031: 60 days after 1 November.
FAKE_CALENDARS = Path(__file__).resolve().parent / "fixtures" / "calendars"
LAST_GOOD_DAY = datetime(2031, 11, 1, 9, 0, tzinfo=EXCHANGE_TZ)


def clock_at(now: datetime) -> SimClock:
    return SimClock(now, lambda *_: None, lambda: False, lambda: None)


def sessions_file(directory: Path, exchange: str, start: date, end: date) -> None:
    text = (
        "kind: sessions\nversion: '1'\nfake: true\n"
        f"exchange: {exchange}\ncovers: {{from: {start}, to: {end}}}\n"
        "weekend: [saturday, sunday]\nregular: {open: '10:00', close: '16:00'}\nholidays: []\n"
    )
    (directory / f"FAKE_sessions_{exchange}.yaml").write_text(text, encoding="utf-8")


def check_coverage(mode: Mode, directory: Path, now: datetime) -> None:
    calendar = load_calendar(directory, allow_fake=True)
    check_calendar_coverage(mode, calendar.provenance, clock_at(now))


@pytest.mark.parametrize("mode", [Mode.PAPER, Mode.LIVE])
def test_coverage_of_exactly_60_days_is_enough(mode: Mode) -> None:
    check_coverage(mode, FAKE_CALENDARS, LAST_GOOD_DAY)


@pytest.mark.parametrize("mode", [Mode.PAPER, Mode.LIVE])
def test_coverage_of_59_days_is_refused_naming_file_and_date(mode: Mode) -> None:
    with pytest.raises(ProfileError) as refused:
        check_coverage(mode, FAKE_CALENDARS, LAST_GOOD_DAY + timedelta(days=1))
    message = str(refused.value)
    assert "FAKE_sessions_NSE.yaml" in message
    assert "FAKE_sessions_BSE.yaml" in message
    assert "2031-12-31" in message


@pytest.mark.parametrize("mode", [Mode.BACKTEST, Mode.RECORD])
def test_backtest_and_record_are_not_refused(mode: Mode) -> None:
    check_coverage(mode, FAKE_CALENDARS, datetime(2040, 1, 1, tzinfo=EXCHANGE_TZ))


def test_only_the_file_that_runs_out_is_named(tmp_path: Path) -> None:
    sessions_file(tmp_path, "NSE", date(2031, 1, 1), date(2031, 12, 31))
    sessions_file(tmp_path, "BSE", date(2031, 1, 1), date(2031, 11, 30))
    with pytest.raises(ProfileError) as refused:
        check_coverage(Mode.PAPER, tmp_path, LAST_GOOD_DAY)
    message = str(refused.value)
    assert "FAKE_sessions_BSE.yaml" in message
    assert "2031-11-30" in message
    assert "NSE" not in message


def test_a_file_that_has_not_started_yet_is_refused(tmp_path: Path) -> None:
    sessions_file(tmp_path, "NSE", date(2031, 11, 2), date(2032, 12, 31))
    with pytest.raises(ProfileError, match="FAKE_sessions_NSE.yaml"):
        check_coverage(Mode.PAPER, tmp_path, LAST_GOOD_DAY)


def test_today_is_the_date_in_india() -> None:
    # 20:00 UTC on 1 November is already 2 November in Asia/Kolkata.
    with pytest.raises(ProfileError):
        check_coverage(Mode.PAPER, FAKE_CALENDARS, datetime(2031, 11, 1, 20, 0, tzinfo=UTC))


def test_no_sessions_file_is_refused() -> None:
    with pytest.raises(ProfileError, match="no sessions file"):
        check_calendar_coverage(Mode.PAPER, (), clock_at(LAST_GOOD_DAY))


# --- Lot size policy (P1-9) --------------------------------------------------------------

FIXED_LOTS = {"policy": "fixed", "values": {"NIFTY": 65, "SENSEX": 20}}


def test_backtest_accepts_a_fixed_lot_size_policy() -> None:
    check_profile(config("backtest", broker=SIMULATED, lot_size_policy=FIXED_LOTS))


@pytest.mark.parametrize(
    ("mode", "fields"),
    [("record", {}), ("paper", {"broker": SIMULATED}), ("live", {"broker": REAL})],
)
def test_every_other_profile_refuses_a_fixed_lot_size_policy(
    mode: str, fields: dict[str, object]
) -> None:
    check_profile(config(mode, **fields), confirm_live=True)  # fine without the policy
    with pytest.raises(ProfileError, match="lot size policy"):
        check_profile(config(mode, lot_size_policy=FIXED_LOTS, **fields), confirm_live=True)


# --- Credentials by profile (P1-5) -------------------------------------------------------

DATA_FEED = {"name": "zerodha", "data_credentials": "zerodha_data"}


@pytest.mark.parametrize(
    "fields",
    [
        {"feed": DATA_FEED},
        {"feed": DATA_FEED, "broker": SIMULATED},
        {"broker": {"name": "simulated", "trading_credentials": "zerodha_trading"}},
    ],
)
def test_backtest_refuses_any_credential_set(fields: dict[str, object]) -> None:
    with pytest.raises(ProfileError, match="credentials"):
        check_profile(config("backtest", **fields))


@pytest.mark.parametrize("mode", ["record", "paper"])
def test_record_and_paper_take_data_but_refuse_trading_credentials(mode: str) -> None:
    check_profile(config(mode, feed=DATA_FEED))
    with pytest.raises(ProfileError):
        check_profile(config(mode, feed=DATA_FEED, broker=REAL))


# --- A fresh instrument snapshot (P1-4) -------------------------------------------------


def ist(month: int, day: int, hour: int = 9, minute: int = 0) -> datetime:
    return datetime(2031, month, day, hour, minute, tzinfo=EXCHANGE_TZ)


def freshness(mode: Mode, latest: datetime | None, now: datetime) -> None:
    calendar = load_calendar(FAKE_CALENDARS, allow_fake=True)
    check_snapshot_freshness(mode, calendar, lambda: latest, clock_at(now))


RUNNING_PROFILES = [Mode.PAPER, Mode.RECORD, Mode.LIVE]


def test_the_earliest_time_is_half_past_eight() -> None:
    assert time(8, 30) == SNAPSHOT_NOT_BEFORE


@pytest.mark.parametrize("mode", RUNNING_PROFILES)
@pytest.mark.parametrize(
    "latest",
    [ist(3, 3, 8, 30), ist(3, 3, 12, 0), ist(3, 3, 8, 30).astimezone(UTC)],
)
def test_a_snapshot_of_this_morning_is_accepted(mode: Mode, latest: datetime) -> None:
    freshness(mode, latest, ist(3, 3, 12, 30))


@pytest.mark.parametrize("mode", RUNNING_PROFILES)
@pytest.mark.parametrize(
    ("latest", "named"),
    [
        (ist(3, 3, 8, 29), "2031-03-03 08:29 IST"),  # today, too early
        (ist(3, 2, 12, 0), "2031-03-02 12:00 IST"),  # yesterday
        (ist(3, 4, 9, 0), "2031-03-04 09:00 IST"),  # a later day is not today
    ],
)
def test_any_other_snapshot_is_refused_naming_its_date(
    mode: Mode, latest: datetime, named: str
) -> None:
    with pytest.raises(ProfileError, match=named):
        freshness(mode, latest, ist(3, 3, 9, 30))


@pytest.mark.parametrize("mode", RUNNING_PROFILES)
def test_no_snapshot_is_refused_on_a_trading_day(mode: Mode) -> None:
    with pytest.raises(ProfileError, match="no instrument snapshot"):
        freshness(mode, None, ist(3, 3))


@pytest.mark.parametrize("now", [ist(3, 8), ist(3, 9)])  # Saturday and Sunday
def test_nothing_is_checked_on_a_non_trading_day(now: datetime) -> None:
    calendar = load_calendar(FAKE_CALENDARS, allow_fake=True)

    def must_not_be_read() -> datetime | None:
        raise AssertionError("the database was read")

    check_snapshot_freshness(Mode.LIVE, calendar, must_not_be_read, clock_at(now))


@pytest.mark.parametrize(
    "now",
    [
        ist(1, 14),  # holiday at NSE, open at BSE
        ist(2, 16),  # an NSE special session on a Sunday
    ],
)
def test_a_day_with_a_session_on_any_exchange_is_a_trading_day(now: datetime) -> None:
    with pytest.raises(ProfileError, match="no instrument snapshot"):
        freshness(Mode.PAPER, None, now)


def test_the_day_is_the_date_in_india() -> None:
    # Friday 20:00 UTC is already Saturday in India.
    freshness(Mode.PAPER, None, datetime(2031, 3, 7, 20, 0, tzinfo=UTC))


def test_a_backtest_is_never_refused() -> None:
    freshness(Mode.BACKTEST, None, ist(3, 3))
    freshness(Mode.BACKTEST, None, datetime(2040, 1, 2, tzinfo=EXCHANGE_TZ))


def test_a_date_the_calendar_does_not_cover_is_refused() -> None:
    with pytest.raises(ProfileError, match="covered range"):
        freshness(Mode.RECORD, None, datetime(2032, 3, 3, tzinfo=EXCHANGE_TZ))
