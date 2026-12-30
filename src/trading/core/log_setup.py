"""Structured logging: one JSON object per line, each with run_id and mode (spec section 4).

An HTTP error can carry a request header or a token, so a traceback is reduced to exception types
and stack frames: no messages, notes or source lines. The one exception is the message of a
SafeMessageError, which is redacted and written (decision 29).
Field names and secret-shaped text are also redacted, as a safety net only. It does not replace
the rule never to log secrets.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import math
import re
import secrets
import sys
import threading
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from types import TracebackType
from typing import TextIO

from trading.core.errors import SafeMessageError
from trading.core.interfaces import Clock
from trading.core.types import Mode

REDACTED = "***"

# Compared with a field name ignoring case, '_' and '-'.
_SENSITIVE_NAMES = ("token", "secret", "password", "apikey", "authorization")

_PATTERNS = (
    # name=value, name: value and quoted forms, including 'Authorization: token key:secret'
    (
        re.compile(
            r"""((?:token|secret|password|passwd|api[_-]?key|authorization)[\w-]*\\*["']?"""
            r"""\s*[:=]\s*\\*)(b?"[^"]*"|b?'[^']*'|(?:(?:bearer|token|basic)\s+)?[^\s,;&)}\]"']+)""",
            re.IGNORECASE,
        ),
        rf"\1{REDACTED}",
    ),
    (
        re.compile(r"\b(bearer|basic)\s+[A-Za-z0-9._~+/=:-]{8,}", re.IGNORECASE),
        rf"\1 {REDACTED}",
    ),
    (re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+"), REDACTED),  # JSON web token
    (re.compile(r"(://[^/\s:@]+:)[^/\s@]+@"), rf"\1{REDACTED}@"),  # password in a URL
    (re.compile(r"(/bot\d+:)[\w-]+"), rf"\1{REDACTED}"),  # Telegram bot URL
)

_MAX_DEPTH = 6
_MAX_EXCEPTIONS = 20
_MAX_FRAMES = 50

# What every LogRecord has. Anything else on a record came in through `extra`.
_STANDARD = frozenset(logging.makeLogRecord({}).__dict__) | {"message", "asctime", "taskName"}
_FIXED = frozenset({"ts", "level", "logger", "message", "run_id", "mode", "exception"})

_log = logging.getLogger(__name__)


def make_run_id(
    mode: Mode, clock: Clock, token_hex: Callable[[int], str] = secrets.token_hex
) -> str:
    """`<mode>-<YYYYMMDDTHHMMSSZ>-<8 hex>`. Pass a RealClock in every profile."""
    started = clock.now().astimezone(UTC)
    return f"{mode.value}-{started:%Y%m%dT%H%M%SZ}-{token_hex(4)}"


def configure_logging(
    *,
    run_id: str,
    mode: Mode,
    clock: Clock,
    level: int = logging.INFO,
    stream: TextIO | None = None,
    log_file: Path | None = None,
) -> None:
    """Send every log record to `stream` (stderr) as JSON. Safe to call again.

    With `log_file`, the same lines are also appended to that file; its folder is created.

    Also takes over warnings and uncaught exceptions, which would otherwise be printed with
    their text. `clock` gives `ts`, so a backtest logs simulated time.
    """
    handlers: list[logging.Handler] = [_Handler(stream)]
    if log_file is not None:  # opened first, so a failure leaves the earlier setup in place
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(_FileHandler(log_file, encoding="utf-8"))
    formatter = _JsonFormatter(run_id, mode, clock)
    root = logging.getLogger()
    console = (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__)
    for old in root.handlers[:]:
        # An earlier call of ours, or a plain console handler that would write unredacted text.
        if isinstance(old, _Handler | _FileHandler) or (
            isinstance(old, logging.StreamHandler) and old.stream in console
        ):
            root.removeHandler(old)
            if isinstance(old, _FileHandler):
                old.close()
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)
    root.setLevel(level)
    logging.captureWarnings(True)
    sys.excepthook = _uncaught
    threading.excepthook = _uncaught_in_thread
    sys.unraisablehook = _unraisable


def _uncaught(
    kind: type[BaseException], error: BaseException, traceback: TracebackType | None
) -> None:
    _log.critical("uncaught exception", exc_info=(kind, error, traceback))


def _uncaught_in_thread(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is SystemExit:
        return
    _log.critical(
        "uncaught exception in thread %s",
        args.thread.name if args.thread else "unknown",
        exc_info=args.exc_value,
    )


def _unraisable(args: sys.UnraisableHookArgs) -> None:
    _log.error("exception that could not be raised", exc_info=args.exc_value)


def _report_unwritten(record: logging.LogRecord) -> None:
    # logging's default prints the message and its arguments as they are.
    with suppress(Exception):
        sys.stderr.write(f"a log record from {record.name} could not be written\n")


class _Handler(logging.StreamHandler[TextIO]):
    def handleError(self, record: logging.LogRecord) -> None:
        _report_unwritten(record)


class _FileHandler(logging.FileHandler):
    def handleError(self, record: logging.LogRecord) -> None:
        _report_unwritten(record)


class _JsonFormatter(logging.Formatter):
    def __init__(self, run_id: str, mode: Mode, clock: Clock) -> None:
        super().__init__()
        self._run_id = run_id
        self._mode = mode.value
        self._clock = clock

    def format(self, record: logging.LogRecord) -> str:
        ts = None
        with suppress(Exception):  # a record without a time is better than a lost record
            ts = self._clock.now().isoformat()
        entry: dict[str, object] = {
            "ts": ts,
            "level": record.levelname,
            "logger": record.name,
            "message": "",
            "run_id": self._run_id,
            "mode": self._mode,
        }
        error = record.exc_info[1] if record.exc_info else None
        try:
            entry["message"] = _message(record, error)
        except Exception as problem:
            template = record.msg if isinstance(record.msg, str) else type(record.msg).__name__
            entry["message"] = _redact(template)
            entry["format_error"] = type(problem).__name__
        if error is not None:
            entry["exception"] = "\n".join(_describe(error, set()))
        for key, value in record.__dict__.items():
            if key in _STANDARD:
                continue
            name = f"extra_{key}" if key in _FIXED else key
            try:
                entry[name] = REDACTED if _is_sensitive(key) else _clean(value, 0)
            except Exception as problem:
                entry[name] = f"<unprintable: {type(problem).__name__}>"
        return json.dumps(entry)


def _message(record: logging.LogRecord, error: BaseException | None) -> str:
    message = str(_argument(record.msg, 0))
    args: object = record.args
    if args:
        if isinstance(args, Mapping):
            message = message % _argument(args, 0)
        else:
            assert isinstance(args, tuple)
            message = message % tuple(_argument(item, 0) for item in args)
    # Some libraries (asyncio for one) put the exception's own text in the message.
    if error is not None:
        for found in _chain(error):
            if isinstance(found, SafeMessageError):
                continue
            for render in (repr, str):
                text = ""
                with suppress(Exception):
                    text = render(found)
                if len(text) >= 4:  # shorter ones would cut up ordinary words
                    message = message.replace(text, type(found).__name__)
    return _redact(message)


def _argument(value: object, depth: int) -> object:
    """A message argument: exceptions and sensitive fields are removed, other types are kept."""
    if isinstance(value, BaseException):
        return _exception_text(value, type(value).__name__)
    if depth >= _MAX_DEPTH:
        return "..."
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        value = {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        return {
            key: REDACTED if _is_sensitive(key) else _argument(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_argument(item, depth + 1) for item in value]
    if isinstance(value, tuple | set | frozenset):
        return tuple(_argument(item, depth + 1) for item in value)
    return value


def _clean(value: object, depth: int) -> object:
    """An extra field as JSON. An object of unknown type shows only its type name."""
    if isinstance(value, Enum):
        return _clean(value.value, depth)
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, str):
        return _redact(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date | datetime):
        return value.isoformat()
    if isinstance(value, BaseException):
        return _exception_text(value, type(value).__name__)
    if depth >= _MAX_DEPTH:
        return "..."
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        value = {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        return {
            _redact(str(key)): REDACTED if _is_sensitive(key) else _clean(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [_clean(item, depth + 1) for item in value]
    return f"<{type(value).__name__}>"


def _exception_text(error: BaseException, name: str) -> str:
    """`name`, with the redacted message only if the class promised it is safe."""
    message = ""
    if isinstance(error, SafeMessageError):
        with suppress(Exception):
            message = _redact(str(error))
    # Not 'name: message', which redaction would read as a value for a name such as SecretNotFound.
    return f"{name}({message})" if message else name


def _is_sensitive(name: object) -> bool:
    plain = str(name).lower().replace("_", "").replace("-", "")
    return any(word in plain for word in _SENSITIVE_NAMES)


def _redact(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _chain(error: BaseException) -> list[BaseException]:
    """The exception and every cause, context and group member behind it."""
    found: list[BaseException] = []
    waiting = [error]
    while waiting and len(found) < _MAX_EXCEPTIONS:
        current = waiting.pop(0)
        if any(current is other for other in found):
            continue
        found.append(current)
        behind = [current.__cause__, current.__context__]
        waiting += [item for item in behind if item is not None]
        if isinstance(current, BaseExceptionGroup):
            waiting += current.exceptions
    return found


def _describe(error: BaseException, seen: set[int]) -> list[str]:
    """Like a Python traceback, oldest cause first, with types and frames only."""
    if id(error) in seen or len(seen) >= _MAX_EXCEPTIONS:
        return []
    seen.add(id(error))
    lines: list[str] = []
    before = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    if before is not None:
        lines += _describe(before, seen)
        lines.append("-- which led to --")
    frames = []
    traceback = error.__traceback__
    while traceback is not None:
        code = traceback.tb_frame.f_code
        frames.append(f'  File "{code.co_filename}", line {traceback.tb_lineno}, in {code.co_name}')
        traceback = traceback.tb_next
    lines += frames[-_MAX_FRAMES:]
    lines.append(_exception_text(error, type(error).__qualname__))
    if isinstance(error, BaseExceptionGroup):
        for member in error.exceptions:
            lines.append("-- group member --")
            lines += _describe(member, seen)
    return lines
