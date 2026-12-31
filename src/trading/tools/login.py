"""The owner's daily login command (card P1-10).

    python -m trading.tools.login [--keep-raw] [--reference-db PATH]

Logs in to Zerodha, checks the session, downloads the four instrument dumps and logs out. The
dumps are parsed and saved as one snapshot in the reference database (--reference-db names
another one). The expiries of the saved list are then checked against the calendar in
config/calendars/, and the trading days that have no snapshot of their own since the last one are
named. A run that saves no snapshot publishes a SystemAlert; for now an alert only reaches the log
file. The raw files are written under data/samples/zerodha/ only with --keep-raw, or
when the snapshot is refused or fails, so that the problem can be looked at. A file that is
already there is never overwritten.

The access token is held in memory only. The redirect URL and the request token are typed at a
hidden prompt: no argument or environment variable takes them. Printed: the login page line, the
prompt, the state, the expiry, error type names, the snapshot id and number of instruments, what
became of the raw files, and the report of the checks. Nothing else.
"""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import io
import logging
import os
import sys
import warnings
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit

from trading.core.bus import InProcessEventBus
from trading.core.calendar import FileCalendar, load_calendar
from trading.core.clock import EXCHANGE_TZ, RealClock
from trading.core.config import StorageConfig
from trading.core.env_secrets import EnvSecretsProvider
from trading.core.errors import SafeMessageError
from trading.core.events import SystemAlert
from trading.core.interfaces import Clock, SecretNotFound
from trading.core.log_setup import configure_logging, make_run_id
from trading.core.models import InstrumentRecord
from trading.core.types import Mode, SessionState, Severity
from trading.instruments import checks, refresh
from trading.instruments.loaders.zerodha import EXCHANGES, load_index_links
from trading.sessions.manager import (
    BrokerSessions,
    CredentialRole,
    SessionError,
    SessionUnavailable,
    secret_name,
)
from trading.sessions.transport import (
    HttpFactory,
    KiteMarketData,
    KiteSessionCalls,
    RateLimits,
    https_connection,
)
from trading.sessions.zerodha import BROKER, ZerodhaLogin
from trading.storage.audit import AuditLog
from trading.storage.sqlite import SqliteInstrumentStore

REPOSITORY = Path(__file__).resolve().parents[3]
LINKS_FILE = Path("config") / "zerodha-index-links.yaml"
CALENDAR_DIR = Path("config") / "calendars"
LOGIN_PAGE = "https://kite.zerodha.com/connect/login"
PROMPT = "redirect URL or request token (hidden): "
MAX_INPUT = 4096
NO_PREVIOUS = "skipped trading days: not checked (no earlier snapshot)"

_log = logging.getLogger(__name__)


class LoginRefused(SafeMessageError):
    """The command will not go on. Only the class name is printed."""


class ExtraArgument(LoginRefused):
    pass


class TradingVariableSet(LoginRefused):
    pass


class MissingVariable(LoginRefused):
    pass


class NotATerminal(LoginRefused):
    pass


class BadRedirectInput(LoginRefused):
    pass


class EmptyDownload(LoginRefused):
    pass


class Terminal(Protocol):
    def interactive(self) -> bool: ...

    def show(self, line: str) -> None: ...

    def read_hidden(self, prompt: str) -> str: ...


class ConsoleTerminal:
    def interactive(self) -> bool:
        return sys.stdin.isatty()

    def show(self, line: str) -> None:
        print(line, flush=True)

    def read_hidden(self, prompt: str) -> str:
        with warnings.catch_warnings():
            # getpass warns and then echoes if it cannot hide the input. Stop at the warning.
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass(prompt)


def parse_request_token(typed: str) -> str:
    """The token from a pasted redirect URL, or a bare token. Raises without the input."""
    value = typed.strip()
    if len(value) > MAX_INPUT:
        raise BadRedirectInput("the input is too long")
    if "://" in value:
        found: list[str] = []
        with contextlib.suppress(ValueError):  # its text could quote the input
            query = parse_qsl(urlsplit(value).query, keep_blank_values=True)
            found = [item for name, item in query if name == "request_token"]
        value = found[0] if len(found) == 1 else ""
    if not value or any(c.isspace() or c in "?&=/" for c in value):
        raise BadRedirectInput("there is no single request token in the input")
    return value


def _options(argv: Sequence[str]) -> tuple[bool, Path]:
    """Whether to keep the raw files, and where the snapshot goes."""
    keep_raw = False
    database: Path | None = None
    rest = list(argv)
    while rest:
        match rest:
            case ["--keep-raw", *after] if not keep_raw:
                keep_raw = True
            case ["--reference-db", path, *after] if (
                database is None and path and "://" not in path and not path.startswith("-")
            ):
                database = Path(path)
            case _:
                raise ExtraArgument("the arguments are not [--keep-raw] [--reference-db PATH]")
        rest = after
    return keep_raw, database or Path(StorageConfig().reference_db)


def _preflight(environ: Mapping[str, str], terminal: Terminal) -> None:
    """Everything that can be refused before the prompt."""
    if any(name.upper().startswith("TRADING_") for name in environ):
        raise TradingVariableSet("a TRADING_ variable is set")
    secrets = EnvSecretsProvider(environ)
    for field in ("API_KEY", "API_SECRET"):
        try:
            secrets.get(secret_name(CredentialRole.DATA, BROKER, field))
        except SecretNotFound:
            raise MissingVariable("a DATA_ variable is not set") from None
    if not terminal.interactive():
        raise NotATerminal("the input cannot be hidden")


def _write_raw(folder: Path, day: date, dumps: Mapping[str, bytes]) -> tuple[str, bool]:
    """Never overwrites. Returns the line to show, and False if the files could not be written."""
    try:
        for exchange in EXCHANGES:
            if any(folder.glob(f"instruments-{exchange}-{day.isoformat()}.csv*")):
                return "today's raw dumps are already there, nothing was written", True
        _save(folder, day, dumps)
    except OSError as error:
        _log.error("the raw dumps could not be saved", exc_info=error)
        return f"the raw dumps could not be saved ({type(error).__name__})", False
    return "raw dumps saved to data/samples/zerodha/", True


def _save(folder: Path, day: date, dumps: Mapping[str, bytes]) -> None:
    """All four or none. Never overwrites."""
    folder.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    try:
        for exchange, body in dumps.items():
            suffix = ".csv.gz" if body.startswith(b"\x1f\x8b") else ".csv"
            path = folder / f"instruments-{exchange}-{day.isoformat()}{suffix}"
            with path.open("xb") as file:
                created.append(path)
                file.write(body)
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise


def _check_snapshot(
    records: Sequence[InstrumentRecord],
    previous: datetime | None,
    calendar_dir: Path,
    terminal: Terminal,
    clock: Clock,
    alert: Callable[[Severity, str], None],
) -> None:
    """Reports only: the snapshot is already saved, and the master's dates are used."""

    def show(line: str) -> None:
        terminal.show(line)
        _log.info("%s", line)

    def not_done(check: str, state: str, error: Exception) -> None:
        _log.error("the %s failed", check, exc_info=error)
        show(f"{check}: {state} ({type(error).__name__})")
        alert(Severity.WARNING, f"{check} {state}: {type(error).__name__}")

    def expiries(calendar: FileCalendar) -> None:
        report = checks.check_expiries(records, calendar, clock.now())
        for line in report.lines():
            show(line)
        if report.flagged:
            alert(Severity.WARNING, f"expiry check: {report.flagged} flagged")

    def skipped(calendar: FileCalendar, since: datetime) -> None:
        days = checks.skipped_days(calendar, since, clock.now())
        show(checks.skipped_line(since, days))
        if days:
            alert(Severity.WARNING, f"skipped trading days: {len(days)}")

    try:
        calendar = load_calendar(calendar_dir)
    except Exception as error:
        not_done("expiry check", "not done", error)
        if previous is None:
            show(NO_PREVIOUS)
        else:
            not_done("skipped trading days", "not checked", error)
        return
    try:
        expiries(calendar)
    except Exception as error:
        not_done("expiry check", "not done", error)
    if previous is None:
        show(NO_PREVIOUS)
        return
    try:
        skipped(calendar, previous)
    except Exception as error:
        not_done("skipped trading days", "not checked", error)


async def run(
    argv: Sequence[str],
    *,
    environ: Mapping[str, str],
    terminal: Terminal,
    clock: Clock,
    root: Path,
    connect_http: HttpFactory = https_connection,
) -> int:
    """0 only if the login, the check, all four downloads, the snapshot, the raw files if asked
    for, and the logout worked."""
    run_id = make_run_id(Mode.RECORD, clock)
    try:
        configure_logging(
            run_id=run_id,
            mode=Mode.RECORD,
            clock=clock,
            stream=io.StringIO(),  # the console shows the command's own lines only
            log_file=root / "data" / "logs" / f"login-{run_id}.jsonl",
        )
    except OSError as error:  # before the hooks are set, so it would print a traceback
        terminal.show(f"error: {type(error).__name__}")
        return 1
    bus = InProcessEventBus(lambda fault: _log.error("an event handler failed"))
    bus.subscribe(SystemAlert, lambda alert: _log.error("alert: %s", alert.message))

    def alert(severity: Severity, message: str) -> None:
        bus.publish(
            SystemAlert(ts=clock.now(), severity=severity, message=message, module=__name__)
        )

    def no_snapshot(error: BaseException) -> None:
        alert(Severity.CRITICAL, f"no instrument snapshot: {type(error).__name__}")

    def report(error: BaseException) -> None:
        _log.error("the login command failed", exc_info=error)
        cause = error.failure if isinstance(error, SessionError) else None
        name = type(error).__name__
        terminal.show(f"error: {name} ({cause})" if cause else f"error: {name}")

    folder = root / "data" / "samples" / "zerodha"
    day = clock.now().astimezone(EXCHANGE_TZ).date()
    try:
        keep_raw, database = _options(argv)  # first: no argument is ever repeated
        _preflight(environ, terminal)
        links = load_index_links(root / LINKS_FILE)
    except Exception as error:
        report(error)
        no_snapshot(error)
        bus.dispatch_pending()
        return 1

    secrets = EnvSecretsProvider(environ)
    limits = RateLimits(clock)
    calls = KiteSessionCalls(clock=clock, bus=bus, limits=limits, connect_http=connect_http)
    provider = ZerodhaLogin(calls=calls, secrets=secrets, role=CredentialRole.DATA, clock=clock)
    sessions = BrokerSessions(
        [provider],
        clock=clock,
        bus=bus,
        audit=AuditLog(root / "data" / "sessions" / "audit.jsonl"),
        renew_before=timedelta(0),  # a one-off command never renews
        max_attempts=1,  # a request token can be used once
    )
    transport = KiteMarketData(
        sessions=sessions,
        secrets=secrets,
        clock=clock,
        bus=bus,
        limits=limits,
        connect_http=connect_http,
    )

    def held() -> bool:
        with contextlib.suppress(SessionUnavailable):
            sessions.session(BROKER)
            return True
        return False

    code = 1
    saved = False
    try:
        key = secrets.get(secret_name(CredentialRole.DATA, BROKER, "API_KEY"))
        terminal.show(f"login page: {LOGIN_PAGE}?{urlencode({'v': 3, 'api_key': key})}")
        provider.offer_request_token(parse_request_token(terminal.read_hidden(PROMPT)))
        try:
            sessions.login(BROKER)
            sessions.ensure_valid(BROKER)
        finally:
            terminal.show(f"state: {sessions.health(BROKER).name}")
            if sessions.health(BROKER) is SessionState.VALID:
                expires = sessions.session(BROKER).expires_at.astimezone(EXCHANGE_TZ)
                terminal.show(f"expires: {expires:%Y-%m-%d %H:%M} IST")
        dumps: dict[str, bytes] = {}
        for exchange in EXCHANGES:
            dumps[exchange] = await transport.instruments(exchange)
            if not dumps[exchange]:
                raise EmptyDownload("a download was empty")
        store = SqliteInstrumentStore(root / database)
        try:
            previous = store.latest_taken_at()
            done = refresh.refresh(dumps, clock.now(), links, store)
        except Exception:
            line, _ = _write_raw(folder, day, dumps)
            terminal.show(f"no snapshot: {line}")
            raise
        saved = True
        terminal.show(f"snapshot saved: {done.snapshot_id}, {done.records} instruments")
        written = True
        if keep_raw:
            line, written = _write_raw(folder, day, dumps)
            terminal.show(line)
        _check_snapshot(done.listed, previous, root / CALENDAR_DIR, terminal, clock, alert)
        code = 0 if written else 1
    except (Exception, asyncio.CancelledError, KeyboardInterrupt) as error:
        report(error)
        if not saved:
            no_snapshot(error)
    finally:
        if held():
            try:
                sessions.logout(BROKER)
            except Exception as error:
                code = 1
                report(error)
            terminal.show(f"state: {sessions.health(BROKER).name}")
        bus.dispatch_pending()
    return code


def main() -> int:
    loops: list[asyncio.AbstractEventLoop] = []

    async def go() -> int:
        loops.append(asyncio.get_running_loop())
        clock = RealClock(
            loops[0],
            report=lambda source, error, at: _log.error("a timer failed", exc_info=error),
            faulted=lambda: False,
            on_reporter_failed=lambda: None,
        )
        return await run(
            sys.argv[1:],
            environ=os.environ,
            terminal=ConsoleTerminal(),
            clock=clock,
            root=REPOSITORY,
        )

    try:
        return asyncio.run(go())
    except KeyboardInterrupt:
        print("error: KeyboardInterrupt")
        return 1


if __name__ == "__main__":
    sys.exit(main())
