"""The owner's history probe and fetch (card P2-6, step A).

    python -m trading.tools.import_history probe [--reference-db PATH]
    python -m trading.tools.import_history fetch [--from DATE] [--to DATE] [--reference-db PATH]
    python -m trading.tools.import_history store [--reference-db PATH] [--allow-shrink]

`store` is step B and is another module, history_store: it is offline and reads no credential.

Gets 1-minute candles of NIFTY 50, India VIX and SENSEX from Zerodha's historical API. It logs in
as the login command does (a hidden prompt for the redirect URL) and always logs out.

`probe` asks a few questions whose answers are not verified: whether the history can be had, the
longest range one request returns in full, how far back it goes and what a candle looks like. It
prints counts, dates and times of day, and notes the longest range it proved. `fetch` asks for the
history, newest first, in ranges no longer than that, and does not ask again for days it has saved.
Without --from it goes back until 60 days in a row hold no candle. It warns of a range, other
than the oldest, whose first candle is more than 5 days after its start, or that has none.

The session setup below repeats that of tools/login.py on purpose: the two commands share the
refusals (`preflight`), not the wiring.

Every response is saved under data/history/zerodha/ as received and is never overwritten. The
files are private: they are never committed or redistributed (decision 51). `probe` and `fetch`
convert nothing: parsing and storing are step B.

Printed: the login page line, the prompt, the state, the expiry, error type names, and the counts,
dates and times of the report. Never a secret, and no other URL.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import urlencode

from trading.core.bus import InProcessEventBus
from trading.core.clock import EXCHANGE_TZ, RealClock
from trading.core.config import StorageConfig
from trading.core.env_secrets import EnvSecretsProvider
from trading.core.events import SystemAlert
from trading.core.interfaces import CandleInterval, Clock, SessionRejected
from trading.core.log_setup import configure_logging, make_run_id
from trading.core.types import InstrumentId, Mode, SessionState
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
from trading.tools.login import (
    LOGIN_PAGE,
    PROMPT,
    ConsoleTerminal,
    LoginRefused,
    Terminal,
    parse_request_token,
    preflight,
)

REPOSITORY = Path(__file__).resolve().parents[3]
HISTORY_DIR = Path("data") / "history" / "zerodha"
PROBE_SUMMARY = "probe.json"
RANGE_TRIALS = (30, 60, 90, 180, 365)  # days in one request
YEARS_BACK = (1, 2, 3, 5, 7, 10, 15)
SAMPLE_DAYS = 7
SLACK_DAYS = 5  # a range may begin or end this far inside, for weekends and holidays
EMPTY_STOP_DAYS = 60  # this long without a candle is taken to be the end of the history
EARLIEST = date(2000, 1, 1)  # a bound on the walk back

_log = logging.getLogger(__name__)
_SAVED = re.compile(r"(\d{4}-\d\d-\d\d)_(\d{4}-\d\d-\d\d)\.json")


@dataclass(frozen=True, slots=True)
class Index:
    name: str  # for lines and folders
    instrument_id: InstrumentId
    underlying: str
    exchange: str  # whose calendar applies


INDICES = (
    Index("NIFTY50", InstrumentId("NSE:NIFTY50"), "NIFTY", "NSE"),
    Index("INDIAVIX", InstrumentId("NSE:INDIAVIX"), "INDIAVIX", "NSE"),
    Index("SENSEX", InstrumentId("BSE:SENSEX"), "SENSEX", "BSE"),
)


class BadArguments(LoginRefused):
    pass


class IndexNotInDatabase(LoginRefused):
    pass


class NoProbe(LoginRefused):
    """There is no readable result of a probe. Run `probe` first."""


class UnexpectedResponse(LoginRefused):
    pass


@dataclass(frozen=True, slots=True)
class Options:
    command: str
    start: date | None
    end: date
    database: Path


@dataclass(frozen=True, slots=True)
class Candles:
    """What is looked at in a response. Prices are not read."""

    times: tuple[datetime, ...]
    widths: frozenset[int]
    any_volume: bool

    @property
    def first(self) -> date:
        return min(self.times).date()

    @property
    def last(self) -> date:
        return max(self.times).date()


def _candles(body: bytes) -> Candles:
    """data.candles, each [timestamp, open, high, low, close, volume] and OI if asked."""
    times: list[datetime] = []
    widths: set[int] = set()
    any_volume = False
    understood = False
    with contextlib.suppress(ValueError, KeyError, TypeError):  # their text could quote the data
        rows = json.loads(body, parse_float=str)["data"]["candles"]
        if isinstance(rows, list) and all(isinstance(r, list) and len(r) in (6, 7) for r in rows):
            for row in rows:
                times.append(datetime.strptime(row[0], "%Y-%m-%dT%H:%M:%S%z"))
                widths.add(len(row))
                any_volume = any_volume or row[5] != 0
            understood = True
    if not understood:
        raise UnexpectedResponse("the candle response was not understood")
    return Candles(tuple(times), frozenset(widths), any_volume)


def _options(argv: Sequence[str], today: date) -> Options:
    """No argument is ever repeated in an error."""
    refused = BadArguments("the arguments are not those of the usage line")
    if not argv or argv[0] not in ("probe", "fetch"):
        raise refused
    command, rest = argv[0], list(argv[1:])
    found: dict[str, str] = {}
    allowed = {"--reference-db"} | ({"--from", "--to"} if command == "fetch" else set())
    while rest:
        if len(rest) < 2 or rest[0] not in allowed or rest[0] in found:
            raise refused
        found[rest[0]] = rest[1]
        rest = rest[2:]
    database = found.get("--reference-db", StorageConfig().reference_db)
    if not database or "://" in database or database.startswith("-"):
        raise refused
    days: dict[str, date] = {}
    for name in ("--from", "--to"):
        if name in found:
            with contextlib.suppress(ValueError):
                days[name] = date.fromisoformat(found[name])
            if name not in days:
                raise refused
    yesterday = today - timedelta(days=1)  # today's candles are not complete
    end = days.get("--to", yesterday)
    start = days.get("--from")
    if end > yesterday or (start is not None and not EARLIEST <= start <= end):
        raise refused
    return Options(command, start, end, Path(database))


def _tokens(database: Path) -> dict[Index, str]:
    store = SqliteInstrumentStore(database, read_only=True)
    records = store.load(None, [index.underlying for index in INDICES]).records
    found = {
        record.instrument_id: mapping.broker_token
        for record in records
        for mapping in record.brokers
        if mapping.broker == BROKER
    }
    if any(index.instrument_id not in found for index in INDICES):
        raise IndexNotInDatabase("an index is not in the reference database")
    return {index: found[index.instrument_id] for index in INDICES}


def _proven(folder: Path) -> dict[Index, int]:
    days: dict[Index, int] = {}
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        largest = json.loads((folder / PROBE_SUMMARY).read_bytes())["largest_range_days"]
        days = {index: int(largest[index.name]) for index in INDICES}
    if not days:
        raise NoProbe("run the probe first")
    return days


def _save(path: Path, body: bytes) -> None:
    """The whole file or none. Never overwrites."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    try:
        part.write_bytes(body)
        if path.exists():
            raise FileExistsError("the file is already there")
        part.rename(path)
    finally:
        part.unlink(missing_ok=True)


async def _ask(transport: KiteMarketData, token: str, start: date, end: date) -> bytes:
    return await transport.candles(
        token,
        CandleInterval.MINUTE,
        datetime.combine(start, time(0, 0), EXCHANGE_TZ),
        datetime.combine(end, time(23, 59, 59), EXCHANGE_TZ),
    )


# --- The probe --------------------------------------------------------------------------


async def _probe(
    transport: KiteMarketData,
    tokens: Mapping[Index, str],
    folder: Path,
    run_id: str,
    today: date,
    show: Callable[[str], None],
) -> int:
    yesterday = today - timedelta(days=1)
    proven: dict[str, int] = {}
    seen_all = True

    async def look(index: Index, start: date, end: date) -> Candles:
        body = await _ask(transport, tokens[index], start, end)
        _save(folder / "probe" / run_id / f"{index.name}_{start}_{end}.json", body)
        return _candles(body)

    async def tried(index: Index, days: int, end: date, what: str) -> Candles | None:
        """None, with a line, if the request failed."""
        try:
            return await look(index, end - timedelta(days=days - 1), end)
        except SessionRejected:
            raise
        except Exception as error:
            _log.error("a probe request failed", exc_info=error)
            show(f"{index.name} {what}: failed ({type(error).__name__})")
            return None

    for index in INDICES:
        largest = 0
        recent = await tried(index, SAMPLE_DAYS, yesterday, f"last {SAMPLE_DAYS} days")
        if recent is None or not recent.times:
            seen_all = False
            if recent is not None:
                show(f"{index.name} last {SAMPLE_DAYS} days: no candles")
        else:
            largest = SAMPLE_DAYS
            local = [moment.astimezone(EXCHANGE_TZ) for moment in recent.times]
            show(
                f"{index.name} last {SAMPLE_DAYS} days: {len(local)} candles on "
                f"{len({moment.date() for moment in local})} days, times of day "
                f"{min(m.time() for m in local):%H:%M} to {max(m.time() for m in local):%H:%M}, "
                f"volume not zero: {'yes' if recent.any_volume else 'no'}, "
                f"values per candle: {', '.join(map(str, sorted(recent.widths)))}"
            )
        for days in RANGE_TRIALS:
            what = f"{days} days in one request"
            answer = await tried(index, days, yesterday, what)
            if answer is None:
                break
            if not answer.times:
                show(f"{index.name} {what}: no candles")
                break
            slack = timedelta(days=SLACK_DAYS)
            whole = (
                answer.first <= yesterday - timedelta(days=days - 1) + slack
                and answer.last >= yesterday - slack
            )
            said = "the whole range" if whole else "not the whole range"
            show(f"{index.name} {what}: {said}, {answer.first} to {answer.last}")
            if not whole:
                break
            largest = days
        for years in YEARS_BACK:
            what = f"{years} year{'' if years == 1 else 's'} ago"
            old = await tried(index, SAMPLE_DAYS, today - timedelta(days=365 * years), what)
            if old is not None:
                found = f"{len(old.times)} candles from {old.first}" if old.times else "no candles"
                show(f"{index.name} {what}: {found}")
        show(f"{index.name} largest range proven: {largest} days")
        proven[index.name] = largest

    # A summary of this run, not a response: it is replaced by the next probe.
    folder.mkdir(parents=True, exist_ok=True)
    (folder / PROBE_SUMMARY).write_text(
        json.dumps({"largest_range_days": proven}), encoding="utf-8"
    )
    return 0 if seen_all else 1


# --- The fetch --------------------------------------------------------------------------


def saved_ranges(folder: Path) -> list[tuple[date, date, Path]]:
    """The saved responses of one index: from, to and file, oldest first."""
    found = []
    for path in folder.glob("*.json"):
        match = _SAVED.fullmatch(path.name)
        if match:
            found.append((date.fromisoformat(match[1]), date.fromisoformat(match[2]), path))
    return sorted(found)


def _late_start(index: Index, start: date, end: date, answer: Candles) -> str | None:
    """The warning for a range whose candles begin late, as a cut or missing answer would."""
    said = f"warning: {index.name}: the request from {start} to {end} has"
    if not answer.times:
        return f"{said} no candles" if (end - start).days + 1 > SLACK_DAYS else None
    late = (answer.first - start).days
    if late <= SLACK_DAYS:
        return None
    return f"{said} its first candle on {answer.first}, {late} days after the start"


async def _fetch_index(
    transport: KiteMarketData,
    index: Index,
    token: str,
    per_request: int,
    options: Options,
    folder: Path,
    run_id: str,
    show: Callable[[str], None],
) -> bool:
    """Newest first, skipping saved days. False if a request failed or there is no candle."""
    target = folder / "minute" / index.name
    saved = saved_ranges(target)
    floor = options.start or EARLIEST
    end = options.end
    count, empty_days = 0, 0
    oldest: date | None = None
    complete = True
    warnings = 0
    held_back: list[str] = []  # shown only if older candles follow: the oldest range starts late
    while end >= floor and (options.start is not None or empty_days < EMPTY_STOP_DAYS):
        covering = next((item for item in saved if item[0] <= end <= item[1]), None)
        if covering is not None:
            start = covering[0]
            answer = _candles(covering[2].read_bytes())
        else:
            older = [item[1] + timedelta(days=1) for item in saved if item[1] < end]
            start = max([floor, end - timedelta(days=per_request - 1), *older])
            try:
                body = await _ask(transport, token, start, end)
                try:
                    answer = _candles(body)
                except UnexpectedResponse:
                    _save(target / f"{start}_{end}.{run_id}.unexpected", body)
                    raise
                _save(target / f"{start}_{end}.json", body)
            except Exception as error:
                _log.error("a history request failed", exc_info=error)
                show(
                    f"{index.name}: the request for {start} to {end} failed "
                    f"({type(error).__name__}); run the same command again to go on"
                )
                if isinstance(error, SessionRejected):
                    raise
                complete = False
                break
        warning = _late_start(index, start, end, answer)
        if answer.times:
            for line in held_back:
                show(line)
            warnings += len(held_back)
            held_back.clear()
            count += len(answer.times)
            oldest = answer.first if oldest is None else min(oldest, answer.first)
            empty_days = 0
        else:
            empty_days += (end - start).days + 1
        if warning is not None:
            held_back.append(warning)
        end = start - timedelta(days=1)
    if oldest is None:
        show(f"{index.name}: no candles")
        return False
    show(f"{index.name}: {count} candles saved, the oldest on {oldest}, warnings: {warnings}")
    return complete


async def _fetch(
    transport: KiteMarketData,
    tokens: Mapping[Index, str],
    proven: Mapping[Index, int],
    options: Options,
    folder: Path,
    run_id: str,
    show: Callable[[str], None],
) -> int:
    code = 0
    for index in INDICES:
        if proven[index] < 1:
            show(f"{index.name}: skipped, the probe proved no range")
            code = 1
            continue
        if not await _fetch_index(
            transport, index, tokens[index], proven[index], options, folder, run_id, show
        ):
            code = 1
    return code


# --- The command ------------------------------------------------------------------------


async def run(
    argv: Sequence[str],
    *,
    environ: Mapping[str, str],
    terminal: Terminal,
    clock: Clock,
    root: Path,
    connect_http: HttpFactory = https_connection,
) -> int:
    """0 only if the login, every request asked for and the logout worked."""
    run_id = make_run_id(Mode.RECORD, clock)
    try:
        configure_logging(
            run_id=run_id,
            mode=Mode.RECORD,
            clock=clock,
            stream=io.StringIO(),  # the console shows the command's own lines only
            log_file=root / "data" / "logs" / f"history-{run_id}.jsonl",
        )
    except OSError as error:
        terminal.show(f"error: {type(error).__name__}")
        return 1
    bus = InProcessEventBus(lambda fault: _log.error("an event handler failed"))
    bus.subscribe(SystemAlert, lambda alert: _log.error("alert: %s", alert.message))

    def show(line: str) -> None:
        terminal.show(line)
        _log.info("%s", line)

    def report(error: BaseException) -> None:
        _log.error("the history command failed", exc_info=error)
        cause = error.failure if isinstance(error, SessionError) else None
        name = type(error).__name__
        terminal.show(f"error: {name} ({cause})" if cause else f"error: {name}")

    today = clock.now().astimezone(EXCHANGE_TZ).date()
    folder = root / HISTORY_DIR
    try:  # everything that can be refused, before the prompt
        options = _options(argv, today)
        preflight(environ, terminal)
        tokens = _tokens(root / options.database)
        proven = _proven(folder) if options.command == "fetch" else {}
    except Exception as error:
        report(error)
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
        if options.command == "probe":
            code = await _probe(transport, tokens, folder, run_id, today, show)
        else:
            code = await _fetch(transport, tokens, proven, options, folder, run_id, show)
    except (Exception, asyncio.CancelledError, KeyboardInterrupt) as error:
        code = 1
        report(error)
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
    if sys.argv[1:2] == ["store"]:
        # Imported here: it imports this module, and needs none of the session code.
        from trading.tools import history_store

        return history_store.run(sys.argv[2:], root=REPOSITORY, show=print)

    async def go() -> int:
        clock = RealClock(
            asyncio.get_running_loop(),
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
