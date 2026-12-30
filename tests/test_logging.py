"""Structured logging tests (task card P0-6). All secrets here are fake."""

from __future__ import annotations

import io
import json
import logging
import sys
import threading
import warnings
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from trading.app.profiles import ProfileError
from trading.core.bus import QueueFullError
from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.config import ConfigError
from trading.core.env_secrets import EnvSecretsProvider
from trading.core.errors import SafeMessageError
from trading.core.interfaces import SecretNotFound
from trading.core.log_setup import configure_logging, make_run_id
from trading.core.types import Mode

# Deliberately matches no secret pattern, so only dropping the text can keep it out.
FAKE = "FAKEq7Zk2mP9xVb4"
START = datetime(2026, 12, 30, 9, 15, tzinfo=EXCHANGE_TZ)
RUN_ID = "backtest-20261230T034500Z-0badf00d"

log = logging.getLogger("trading.test")


def ignore(*args: object) -> None:
    pass


def sim_clock() -> SimClock:
    return SimClock(START, ignore, lambda: False, ignore)


@pytest.fixture
def stream(monkeypatch: pytest.MonkeyPatch) -> Iterator[io.StringIO]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    # configure_logging replaces these hooks; monkeypatch puts them back.
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(sys, "unraisablehook", sys.unraisablehook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    out = io.StringIO()
    configure_logging(run_id=RUN_ID, mode=Mode.BACKTEST, clock=sim_clock(), stream=out)
    yield out
    logging.captureWarnings(False)
    root.handlers[:] = handlers
    root.setLevel(level)


def records(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def only(stream: io.StringIO) -> dict[str, Any]:
    (record,) = records(stream)
    return record


def test_a_record_is_one_json_line_with_all_fields(stream: io.StringIO) -> None:
    log.info("order %d for %s", 7, "NIFTY", extra={"price": Decimal("101.50")})
    assert only(stream) == {
        "ts": "2026-12-30T09:15:00+05:30",
        "level": "INFO",
        "logger": "trading.test",
        "message": "order 7 for NIFTY",
        "run_id": RUN_ID,
        "mode": "backtest",
        "price": "101.50",
    }


def test_third_party_records_and_warnings_carry_run_id_and_mode(stream: io.StringIO) -> None:
    logging.getLogger("somelib.http").warning("slow")
    warnings.warn("old api", UserWarning, stacklevel=1)
    assert [(r["run_id"], r["mode"]) for r in records(stream)] == [(RUN_ID, "backtest")] * 2


def test_extras_cannot_replace_the_fixed_fields(stream: io.StringIO) -> None:
    log.info("x", extra={"run_id": "forged", "mode": "live", "level": "DEBUG"})
    record = only(stream)
    assert (record["run_id"], record["mode"], record["level"]) == (RUN_ID, "backtest", "INFO")
    assert record["extra_run_id"] == "forged"


def test_run_id_has_the_format_and_uses_the_given_clock_and_random_source() -> None:
    asked: list[int] = []

    def token_hex(size: int) -> str:
        asked.append(size)
        return "0badf00d"

    assert make_run_id(Mode.BACKTEST, sim_clock(), token_hex) == RUN_ID
    assert asked == [4]


def test_the_default_random_source_gives_different_run_ids() -> None:
    first, second = (make_run_id(Mode.PAPER, sim_clock()) for _ in range(2))
    assert first != second
    assert first.startswith("paper-20261230T034500Z-")
    assert len(first.rsplit("-", 1)[1]) == 8


@dataclass
class Session:
    broker: str
    access_token: str


@pytest.mark.parametrize(
    "name",
    [
        "token",
        "access_token",
        "API_KEY",
        "apiKey",
        "api-key",
        "client_secret",
        "password",
        "Authorization",
    ],
)
def test_sensitive_field_names_are_redacted_at_any_depth(
    name: str, stream: io.StringIO
) -> None:
    log.info("x", extra={name: FAKE, "nested": [{"deeper": {name: FAKE}}]})
    record = only(stream)
    assert record[name] == "***"
    assert record["nested"] == [{"deeper": {name: "***"}}]
    assert FAKE not in stream.getvalue()


def test_dataclass_and_unknown_objects_do_not_leak(stream: io.StringIO) -> None:
    class Request:
        def __str__(self) -> str:
            return FAKE

    log.info("x", extra={"session": Session("zerodha", FAKE), "request": Request()})
    record = only(stream)
    assert record["session"] == {"broker": "zerodha", "access_token": "***"}
    assert record["request"] == "<Request>"
    assert FAKE not in stream.getvalue()


@pytest.mark.parametrize(
    "text",
    [
        f"Authorization: token key:{FAKE}",
        f"headers={{'Authorization': 'Bearer {FAKE}'}}",
        f"GET /x?api_key={FAKE}&y=1",
        f"access_token = {FAKE}",
        f'{{"password": "{FAKE} with spaces"}}',
        f"retrying with Bearer {FAKE}",
        f"postgres://user:{FAKE}@db/x",
        f"POST https://api.telegram.org/bot12345:{FAKE}/sendMessage",
        f"jwt eyJ{FAKE}.{FAKE}.{FAKE}",
        f'body="{{\\"access_token\\": \\"{FAKE}\\"}}"',  # JSON inside a JSON string
        f"{{b'authorization': b'token key:{FAKE}'}}",
    ],
)
def test_secret_shaped_text_is_redacted(text: str, stream: io.StringIO) -> None:
    log.info(text)
    log.info("%s", text, extra={"detail": text})
    assert FAKE not in stream.getvalue()
    assert "***" in records(stream)[0]["message"]


def fail() -> None:
    try:
        try:
            raise KeyError(FAKE)
        except KeyError as inner:
            raise RuntimeError(f"request failed: {FAKE}") from inner
    except RuntimeError as error:
        error.add_note(FAKE)
        raise


def caught(raiser: Any = fail) -> Exception:
    try:
        raiser()
    except Exception as error:
        return error
    raise AssertionError("did not raise")


def test_an_exception_is_logged_by_type_and_frames_without_its_text(
    stream: io.StringIO,
) -> None:
    try:
        fail()
    except RuntimeError:
        log.exception("order failed")
    assert FAKE not in stream.getvalue()
    text = only(stream)["exception"]
    assert "RuntimeError" in text
    assert "KeyError" in text
    assert "test_logging.py" in text
    assert "in fail" in text


def test_exception_groups_do_not_leak(stream: io.StringIO) -> None:
    group = ExceptionGroup(FAKE, [caught(), ValueError(FAKE)])
    log.error("many", exc_info=group)
    assert FAKE not in stream.getvalue()
    assert "ValueError" in only(stream)["exception"]


def test_an_exception_passed_as_an_argument_or_extra_is_reduced_to_its_type(
    stream: io.StringIO,
) -> None:
    error = caught()
    log.error("failed: %s", error)
    log.error("failed: %r", [error])
    log.error("%(cause)s", {"cause": error})
    log.error(error)
    log.error("x", extra={"cause": error, "all": [error]})
    assert FAKE not in stream.getvalue()
    assert records(stream)[0]["message"] == "failed: RuntimeError"
    assert records(stream)[-1]["cause"] == "RuntimeError"


def test_a_message_that_repeats_its_exception_is_cleaned(stream: io.StringIO) -> None:
    # asyncio builds messages like this for exceptions nobody retrieved.
    error = caught()
    log.error(f"never retrieved: {error!r} / {error}", exc_info=error)
    assert FAKE not in stream.getvalue()


def test_stack_info_is_not_written(stream: io.StringIO) -> None:
    log.info("where", stack_info=True)
    assert "stack" not in only(stream)


@pytest.mark.parametrize("args", [(FAKE,), (FAKE, FAKE)])
def test_a_bad_format_string_does_not_print_the_arguments(
    args: tuple[str, ...],
    stream: io.StringIO,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pytest's own capture handlers raise on a bad format string.
    root = logging.getLogger()
    ours = [h for h in root.handlers if not type(h).__module__.startswith("_pytest")]
    monkeypatch.setattr(root, "handlers", ours)
    log.info("count %d", *args)
    assert only(stream)["message"] == "count %d"
    assert only(stream)["format_error"] == "TypeError"
    assert FAKE not in stream.getvalue() + capsys.readouterr().err


def test_a_broken_stream_does_not_print_the_record(
    stream: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    stream.close()
    log.error("value %s", FAKE)
    err = capsys.readouterr().err
    assert "could not be written" in err
    assert FAKE not in err


def test_uncaught_exceptions_are_logged_without_their_text(
    stream: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    error = caught()
    sys.excepthook(type(error), error, error.__traceback__)
    thread = threading.Thread(target=fail)
    thread.start()
    thread.join()
    assert [r["level"] for r in records(stream)] == ["CRITICAL", "CRITICAL"]
    assert FAKE not in stream.getvalue() + capsys.readouterr().err


def test_exceptions_that_python_cannot_raise_are_logged_without_their_text(
    stream: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    class Broken:
        def __del__(self) -> None:
            raise RuntimeError(FAKE)

    Broken()
    assert only(stream)["level"] == "ERROR"
    assert FAKE not in stream.getvalue() + capsys.readouterr().err


def test_configuring_twice_does_not_duplicate_handlers(stream: io.StringIO) -> None:
    other = io.StringIO()
    configure_logging(run_id=RUN_ID, mode=Mode.BACKTEST, clock=sim_clock(), stream=other)
    log.info("once")
    assert stream.getvalue() == ""
    assert only(other)["message"] == "once"


def test_an_existing_console_handler_is_removed(
    stream: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    logging.getLogger().addHandler(logging.StreamHandler(sys.stderr))
    out = io.StringIO()
    configure_logging(run_id=RUN_ID, mode=Mode.BACKTEST, clock=sim_clock(), stream=out)
    log.info("secret %s", FAKE)
    assert capsys.readouterr().err == ""


def test_the_default_stream_is_stderr(
    stream: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging(run_id=RUN_ID, mode=Mode.BACKTEST, clock=sim_clock())
    log.info("hello")
    assert json.loads(capsys.readouterr().err)["message"] == "hello"


def test_timestamps_follow_the_injected_clock(stream: io.StringIO) -> None:
    clock = sim_clock()
    out = io.StringIO()
    configure_logging(run_id=RUN_ID, mode=Mode.BACKTEST, clock=clock, stream=out)
    clock.advance_to(datetime(2026, 12, 30, 4, 0, tzinfo=UTC))
    log.info("later")
    assert only(out)["ts"] == "2026-12-30T09:30:00+05:30"


TEXT = "storage root must be set"


@pytest.mark.parametrize(
    "kind", [SafeMessageError, ConfigError, ProfileError, SecretNotFound, QueueFullError]
)
def test_a_safe_message_is_logged_and_identical_foreign_text_is_not(
    kind: type[Exception], stream: io.StringIO
) -> None:
    for error in (kind(TEXT), RuntimeError(TEXT)):
        log.error("failed: %s", error, exc_info=error, extra={"cause": error})
    safe, foreign = records(stream)
    shown = f"{kind.__name__}({TEXT})"
    assert safe["message"] == f"failed: {shown}"
    assert safe["cause"] == shown
    assert safe["exception"].endswith(shown)
    assert TEXT not in json.dumps(foreign)


def test_a_safe_message_is_still_redacted(stream: io.StringIO) -> None:
    error = SafeMessageError(f"refused: Authorization: token key:{FAKE}")
    error.add_note(FAKE)  # notes are not covered by the promise
    log.error("%s", error, exc_info=error, extra={"cause": error})
    assert FAKE not in stream.getvalue()
    assert "refused: Authorization: ***" in only(stream)["exception"]


def test_a_foreign_cause_of_a_safe_error_stays_hidden(stream: io.StringIO) -> None:
    try:
        try:
            raise KeyError(FAKE)
        except KeyError as cause:
            raise ConfigError(TEXT) from cause
    except ConfigError as error:
        log.error("bad config: %s", error, exc_info=error)
    record = only(stream)
    assert record["message"] == f"bad config: ConfigError({TEXT})"
    assert "KeyError" in record["exception"]
    assert FAKE not in stream.getvalue()


def test_queue_full_is_still_a_runtime_error() -> None:
    assert issubclass(QueueFullError, RuntimeError)


def test_the_secrets_providers_message_survives_redaction(stream: io.StringIO) -> None:
    with pytest.raises(SecretNotFound) as caught_error:
        EnvSecretsProvider({}).get("TRADING_ZERODHA_ACCESS_TOKEN")
    log.error("login failed: %s", caught_error.value)
    assert only(stream)["message"] == (
        "login failed: SecretNotFound(secret 'TRADING_ZERODHA_ACCESS_TOKEN' is not set)"
    )


def test_a_log_file_gets_the_same_redacted_lines_as_the_stream(
    stream: io.StringIO, tmp_path: Path
) -> None:
    path = tmp_path / "runs" / "one.log"  # the folder does not exist yet
    out = io.StringIO()
    for _ in range(2):  # configuring again must not duplicate lines
        configure_logging(
            run_id=RUN_ID, mode=Mode.LIVE, clock=sim_clock(), stream=out, log_file=path
        )
    log.info("access_token=%s", FAKE, extra={"api_key": FAKE})
    try:
        raise RuntimeError(FAKE)
    except RuntimeError:
        log.exception("failed")
    assert len(records(out)) == 2
    assert path.read_text(encoding="utf-8") == out.getvalue()
    assert FAKE not in out.getvalue()


def test_configuring_without_a_file_stops_writing_the_earlier_one(
    stream: io.StringIO, tmp_path: Path
) -> None:
    path = tmp_path / "one.log"
    configure_logging(run_id=RUN_ID, mode=Mode.LIVE, clock=sim_clock(), log_file=path)
    configure_logging(run_id=RUN_ID, mode=Mode.LIVE, clock=sim_clock(), stream=io.StringIO())
    log.info("later")
    assert path.read_text(encoding="utf-8") == ""
