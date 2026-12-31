"""The owner's daily login command, P1-10. A fake broker stands in for the network.

The real transport, session manager and Zerodha provider run; only the HTTPS connection, the
terminal and the clock are fakes. No test touches the network.
"""

from __future__ import annotations

import asyncio
import getpass
import gzip
import io
import json
import logging
import ssl
import subprocess
import sys
import threading
import warnings
from collections.abc import Callable, Iterator, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.models import InstrumentSnapshot
from trading.storage.sqlite import SqliteInstrumentStore
from trading.tools import login

NOW = datetime(2031, 3, 3, 8, 0, tzinfo=EXCHANGE_TZ)
KEY = "fakekey-000111"
SECRET = "fakesecret-444555"
REQUEST = "fakerequest-666777"
ACCESS = "faketoken-222333"
REDIRECT = f"http://127.0.0.1/callback?action=login&status=success&request_token={REQUEST}"
ENVIRON = {"DATA_ZERODHA_API_KEY": KEY, "DATA_ZERODHA_API_SECRET": SECRET}
EXCHANGES = ("NSE", "BSE", "NFO", "BFO")
EXCHANGE_CALLS = [f"GET /instruments/{name}" for name in EXCHANGES]
ALL_CALLS = [
    "POST /session/token",
    "GET /user/profile",
    *EXCHANGE_CALLS,
    "DELETE /session/token",
]
ROOT = Path(__file__).resolve().parents[1]


def dump(exchange: str) -> bytes:
    """Made-up rows in Zerodha's format."""
    return (ROOT / "tests" / "fixtures" / "instruments" / f"{exchange}.csv").read_bytes()


class Reply:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = io.BytesIO(body)

    def read(self, amount: int) -> bytes:
        return self._body.read(amount)


class Broker:
    """Answers as the adapter notes describe. `replies` overrides one call."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.forms: list[dict[str, list[str]]] = []
        self.replies: dict[str, tuple[int, bytes] | Exception] = {}
        self.hooks: dict[str, Callable[[], None]] = {}

    def __call__(self, host: str, timeout: float, context: ssl.SSLContext) -> Connection:
        assert host == "api.kite.trade"
        return Connection(self)

    def answer(self, call: str, body: bytes | None) -> Reply:
        self.calls.append(call)
        if call in self.hooks:
            self.hooks[call]()
        if body is not None:
            self.forms.append(parse_qs(body.decode()))
        reply = self.replies.get(call)
        if isinstance(reply, Exception):
            raise reply
        if reply is None:
            data: object = True
            if call == "POST /session/token":
                data = {"access_token": ACCESS, "user_name": "Made Up"}
            if call.startswith("GET /instruments/"):
                return Reply(200, dump(call.rsplit("/", 1)[1]))
            reply = 200, json.dumps({"status": "success", "data": data}).encode()
        return Reply(*reply)


class Connection:
    def __init__(self, broker: Broker) -> None:
        self._broker = broker
        self._reply: Reply | None = None

    def set_debuglevel(self, level: int) -> None:
        assert level == 0

    def request(
        self, method: str, url: str, body: bytes | None, headers: dict[str, str]
    ) -> None:
        self._reply = self._broker.answer(f"{method} {url.split('?')[0]}", body)

    def getresponse(self) -> Reply:
        assert self._reply is not None
        return self._reply

    def close(self) -> None:
        pass


class Terminal:
    def __init__(self, typed: str = REDIRECT, *, interactive: bool = True) -> None:
        self.typed = typed
        self._interactive = interactive
        self.lines: list[str] = []
        self.prompts = 0

    def interactive(self) -> bool:
        return self._interactive

    def show(self, line: str) -> None:
        self.lines.append(line)

    def read_hidden(self, prompt: str) -> str:
        self.prompts += 1
        self.lines.append(prompt)  # what is typed is not shown
        return self.typed


@pytest.fixture(autouse=True)
def logging_restored(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(sys, "unraisablehook", sys.unraisablehook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    yield
    logging.captureWarnings(False)
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers[:] = handlers
    root.setLevel(level)


class Run:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.broker = Broker()
        self.terminal = Terminal()
        self.environ: Mapping[str, str] = ENVIRON
        self.code = -1
        self.now = NOW

    def __call__(self, *argv: str) -> int:
        async def go() -> int:
            clock = SimClock(self.now, lambda *_: None, lambda: False, lambda: None)
            return await login.run(
                argv,
                environ=self.environ,
                terminal=self.terminal,
                clock=clock,
                root=self.root,
                connect_http=self.broker,
            )

        self.code = asyncio.run(go())
        return self.code

    @property
    def output(self) -> str:
        return "\n".join(self.terminal.lines)

    @property
    def saved(self) -> list[Path]:
        return sorted((self.root / "data" / "samples" / "zerodha").glob("*"))

    def files(self) -> list[Path]:
        return [path for path in self.root.rglob("*") if path.is_file()]

    @property
    def database(self) -> Path:
        return self.root / "data" / "reference" / "instruments.sqlite"


@pytest.fixture
def command(tmp_path: Path) -> Run:
    links = tmp_path / "config" / "zerodha-index-links.yaml"
    links.parent.mkdir()
    links.write_bytes((ROOT / "config" / "zerodha-index-links.yaml").read_bytes())
    calendar_files(tmp_path)
    return Run(tmp_path)


UNDERLYINGS = ("NIFTY", "BANKNIFTY", "SENSEX", "MADEUPCO")


def calendar_files(root: Path, *, weekly: str = "thursday", nifty: bool = True) -> None:
    """Made-up calendar data in the test's own folder: every weekday of 2031 is a trading day."""
    folder = root / "config" / "calendars"
    folder.mkdir(parents=True, exist_ok=True)
    for exchange in ("NSE", "BSE"):
        (folder / f"sessions-{exchange}.yaml").write_text(
            "kind: sessions\nversion: '1'\n"
            f"exchange: {exchange}\ncovers: {{from: 2031-01-01, to: 2031-12-31}}\n"
            "weekend: [saturday, sunday]\nregular: {open: '10:00', close: '16:00'}\n"
            "holidays: []\n",
            encoding="utf-8",
        )
    if nifty:
        (folder / "expiry-NIFTY.yaml").write_text(
            "kind: expiry_rules\nversion: '1'\nunderlying: NIFTY\nexchange: NSE\n"
            f"rules:\n  - {{effective_from: 2031-01-01, weekly: {weekly}, monthly: {weekly}}}\n",
            encoding="utf-8",
        )


def snapshot(command: Run, path: str = "data/reference/instruments.sqlite") -> InstrumentSnapshot:
    store = SqliteInstrumentStore(command.root / path, read_only=True)
    return store.load(None, UNDERLYINGS)


def listed(command: Run) -> int:
    """Instruments in the latest snapshot. `snapshot` loads the named underlyings only."""
    return SqliteInstrumentStore(command.database, read_only=True).listed_count()


def again(command: Run, *, days: int = 1, hours: int = 0) -> None:
    command.broker = Broker()
    command.terminal = Terminal()
    command.now += timedelta(days=days, hours=hours)


RAW_SAVED = "raw dumps saved to data/samples/zerodha/"
RAW_THERE = "today's raw dumps are already there, nothing was written"


CHECKED = [
    "expiry check: 5 expiries; 0 off the calendar rule, 0 not on a trading day "
    "(the master's dates are kept)",
    "not checked: 0 outside the calendar; 3 with no expiry rule (trading day only); "
    "5 compared with calendar data the owner has not verified",
    "skipped trading days: not checked (no earlier snapshot)",
]
SINCE = "skipped trading days since the last snapshot (2031-03-03): "


def logged(command: Run) -> str:
    return "".join(
        path.read_text(encoding="utf-8")
        for path in sorted((command.root / "data" / "logs").glob("login-*.jsonl"))
    )


# --- The full run -----------------------------------------------------------------------


def test_the_full_run(command: Run) -> None:
    assert command() == 0
    assert command.broker.calls == ALL_CALLS
    assert command.broker.forms[0]["request_token"] == [REQUEST]
    assert listed(command) == 13
    assert command.saved == []  # no raw file unless asked for


def test_the_printed_output(command: Run) -> None:
    command()
    saved = snapshot(command)
    assert command.terminal.lines == [
        f"login page: https://kite.zerodha.com/connect/login?v=3&api_key={KEY}",
        "redirect URL or request token (hidden): ",
        "state: VALID",
        "expires: 2031-03-04 06:00 IST",
        f"snapshot saved: {saved.snapshot_id}, 13 instruments",
        *CHECKED,
        "state: EXPIRED",
    ]


def test_keep_raw_also_saves_the_four_dumps(command: Run) -> None:
    assert command("--keep-raw") == 0
    assert [p.name for p in command.saved] == sorted(
        f"instruments-{name}-2031-03-03.csv" for name in EXCHANGES
    )
    for name in EXCHANGES:
        path = command.root / "data" / "samples" / "zerodha" / f"instruments-{name}-2031-03-03.csv"
        assert path.read_bytes() == dump(name)
    saved = snapshot(command)
    assert command.terminal.lines[-6:] == [
        f"snapshot saved: {saved.snapshot_id}, 13 instruments",
        RAW_SAVED,
        *CHECKED,
        "state: EXPIRED",
    ]


def test_a_compressed_dump_is_saved_unchanged(command: Run) -> None:
    body = gzip.compress(dump("NSE"))
    command.broker.replies["GET /instruments/NSE"] = (200, body)
    assert command("--keep-raw") == 0
    path = command.root / "data" / "samples" / "zerodha" / "instruments-NSE-2031-03-03.csv.gz"
    assert path.read_bytes() == body


@pytest.mark.parametrize("typed", [REDIRECT, REQUEST, f"  {REQUEST}\n"])
def test_a_redirect_url_and_a_bare_token_both_work(command: Run, typed: str) -> None:
    command.terminal = Terminal(typed)
    assert command() == 0
    assert command.broker.forms[0]["request_token"] == [REQUEST]


def test_the_samples_folder_is_ignored_by_git() -> None:
    path = "data/samples/zerodha/instruments-NSE-2031-03-03.csv"
    assert subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT).returncode == 0


# --- Refusals before anything is sent ---------------------------------------------------


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "http://127.0.0.1/callback?status=success",
        f"http://127.0.0.1/?request_token={REQUEST}&request_token={REQUEST}",
        "http://127.0.0.1/?request_token=",
        f"http://[{REQUEST}",
        f"{REQUEST} {REQUEST}",
        f"request_token={REQUEST}",
        "x" * 4097,
    ],
)
def test_bad_input_fails_before_any_call(command: Run, typed: str) -> None:
    command.terminal = Terminal(typed)
    assert command() == 1
    assert command.broker.calls == []
    assert command.terminal.lines[-1] == "error: BadRedirectInput"
    assert REQUEST not in command.output


@pytest.mark.parametrize(
    ("environ", "argv", "interactive", "error"),
    [
        ({"DATA_ZERODHA_API_KEY": KEY}, (), True, "MissingVariable"),
        ({**ENVIRON, "DATA_ZERODHA_API_SECRET": "  "}, (), True, "MissingVariable"),
        ({**ENVIRON, "TRADING_ZERODHA_API_KEY": "x"}, (), True, "TradingVariableSet"),
        ({**ENVIRON, "trading_other": "x"}, (), True, "TradingVariableSet"),
        (ENVIRON, (REDIRECT,), True, "ExtraArgument"),
        (ENVIRON, ("--request-token", REQUEST), True, "ExtraArgument"),
        (ENVIRON, (), False, "NotATerminal"),
    ],
)
def test_refusals_before_the_prompt(
    command: Run,
    environ: dict[str, str],
    argv: tuple[str, ...],
    interactive: bool,
    error: str,
) -> None:
    command.environ = environ
    command.terminal = Terminal(interactive=interactive)
    assert command(*argv) == 1
    assert command.terminal.lines == [f"error: {error}"]
    assert command.broker.calls == []


def test_todays_raw_files_are_never_overwritten(command: Run) -> None:
    assert command("--keep-raw") == 0
    before = {path: path.read_bytes() for path in command.saved}
    first = snapshot(command)
    again(command, days=0, hours=1)
    renamed = dump("NSE").replace(b"MADEUP INDEX", b"RENAMED INDEX")
    command.broker.replies["GET /instruments/NSE"] = (200, renamed)
    assert command("--keep-raw") == 0  # the snapshot is still taken
    assert RAW_THERE in command.terminal.lines
    assert RAW_SAVED not in command.terminal.lines
    assert snapshot(command).snapshot_id != first.snapshot_id
    assert {path: path.read_bytes() for path in command.saved} == before


def test_a_prompt_that_would_echo_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    typed = io.StringIO(REDIRECT + "\n")
    monkeypatch.setattr(sys, "stdin", typed)
    monkeypatch.setattr(getpass, "getpass", getpass.fallback_getpass)
    with warnings.catch_warnings(), pytest.raises(getpass.GetPassWarning):
        login.ConsoleTerminal().read_hidden("hidden: ")
    assert typed.tell() == 0


# --- Failures ---------------------------------------------------------------------------


def test_a_failed_exchange_shows_its_type(command: Run) -> None:
    command.broker.replies["POST /session/token"] = OSError(f"boom {REQUEST}")
    assert command() == 1
    assert command.broker.calls == ["POST /session/token"]  # one attempt, nothing to log out
    assert command.terminal.lines[-2:] == [
        "state: FAILED",
        "error: LoginFailed (TransportError)",
    ]
    assert command.saved == []
    assert not command.database.exists()


def test_a_failed_profile_check_saves_nothing_and_logs_out(command: Run) -> None:
    command.broker.replies["GET /user/profile"] = (500, b"{}")
    assert command() == 1
    assert command.broker.calls == [
        "POST /session/token",
        "GET /user/profile",
        "DELETE /session/token",
    ]
    assert "error: SessionError (TransportError)" in command.terminal.lines
    assert command.saved == []
    assert not command.database.exists()


@pytest.mark.parametrize("failing", EXCHANGES)
def test_one_failed_download_saves_nothing_and_logs_out(command: Run, failing: str) -> None:
    command.broker.replies[f"GET /instruments/{failing}"] = (500, b"{}")
    assert command() == 1
    assert command.broker.calls[-1] == "DELETE /session/token"
    assert "error: TransportError" in command.terminal.lines
    assert command.saved == []
    assert not command.database.exists()


def test_an_empty_download_is_not_saved(command: Run) -> None:
    command.broker.replies["GET /instruments/BFO"] = (200, b"")
    assert command() == 1
    assert "error: EmptyDownload" in command.terminal.lines
    assert command.saved == []
    assert not command.database.exists()


def test_a_response_over_the_limit_has_its_own_error(
    command: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("trading.sessions.transport._DUMP_CAP", 8)
    assert command() == 1
    assert "error: ResponseTooLarge" in command.terminal.lines
    assert command.broker.calls[-1] == "DELETE /session/token"


def test_a_failed_write_leaves_no_partial_set(
    command: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.open

    def full_disk(path: Path, mode: str = "r", *args: object, **kwargs: object) -> object:
        if "NFO" in path.name and mode == "xb":
            raise OSError("no space")
        return real(path, mode, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(Path, "open", full_disk)
    assert command("--keep-raw") == 1  # the files were asked for
    assert "the raw dumps could not be saved (OSError)" in command.terminal.lines
    assert command.saved == []
    assert listed(command) == 13  # the snapshot is kept
    assert command.broker.calls[-1] == "DELETE /session/token"


def test_ctrl_c_during_a_download_still_logs_out(command: Run) -> None:
    async def go() -> int:
        task = asyncio.current_task()
        assert task is not None
        loop = asyncio.get_running_loop()
        command.broker.hooks["GET /instruments/BSE"] = lambda: (
            loop.call_soon_threadsafe(task.cancel) and None
        )
        clock = SimClock(NOW, lambda *_: None, lambda: False, lambda: None)
        return await login.run(
            (),
            environ=ENVIRON,
            terminal=command.terminal,
            clock=clock,
            root=command.root,
            connect_http=command.broker,
        )

    assert asyncio.run(go()) == 1
    assert command.broker.calls[-1] == "DELETE /session/token"
    assert "error: CancelledError" in command.terminal.lines
    assert command.saved == []
    assert not command.database.exists()


def test_ctrl_c_at_the_prompt_sends_nothing(
    command: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(prompt: str) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(command.terminal, "read_hidden", interrupted)
    assert command() == 1
    assert command.terminal.lines[-1] == "error: KeyboardInterrupt"
    assert command.broker.calls == []


def test_a_log_folder_that_cannot_be_made_is_shown_by_type_only(command: Run) -> None:
    (command.root / "data").write_text("a file where the folder should be", encoding="utf-8")
    assert command() == 1
    (line,) = command.terminal.lines
    assert line.startswith("error: ")
    assert command.broker.calls == []


def test_a_failed_logout_is_reported(command: Run) -> None:
    command.broker.replies["DELETE /session/token"] = (500, b"{}")
    assert command() == 1
    assert "error: SessionError (TransportError)" in command.terminal.lines
    assert listed(command) == 13  # the downloads were good and are kept


# --- Secrets ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failing",
    [None, "POST /session/token", "GET /user/profile", "GET /instruments/NFO",
     "DELETE /session/token"],
)  # fmt: skip
def test_no_secret_reaches_the_output_or_any_file(
    command: Run, failing: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    if failing:
        command.broker.replies[failing] = OSError(f"{KEY} {SECRET} {REQUEST} {ACCESS} {REDIRECT}")
    command("--keep-raw")
    # The database is binary: latin-1 reads any byte and keeps ASCII values findable.
    written = {path: path.read_text(encoding="latin-1") for path in command.files()}
    everywhere = [command.output, caplog.text, *written.values(), *(str(p) for p in written)]
    for text in everywhere:
        for value in (SECRET, REQUEST, ACCESS, REDIRECT):
            assert value not in text
    keyed = [line for line in command.terminal.lines if KEY in line]
    assert keyed == [command.terminal.lines[0]]
    assert all(KEY not in text for text in [caplog.text, *written.values()])


def test_the_saved_dumps_never_contain_a_secret(command: Run) -> None:
    assert command("--keep-raw") == 0
    assert len(command.saved) == 4
    for path in command.saved:
        body = path.read_bytes()
        for value in (KEY, SECRET, REQUEST, ACCESS, REDIRECT):
            assert value.encode() not in body
            assert value not in path.name


def test_the_log_file_and_audit_record_the_run(command: Run) -> None:
    command.broker.replies["GET /instruments/NSE"] = (500, b"{}")
    command()
    (log,) = (command.root / "data" / "logs").glob("login-*.jsonl")
    assert "TransportError" in log.read_text(encoding="utf-8")
    audit = (command.root / "data" / "sessions" / "audit.jsonl").read_text(encoding="utf-8")
    assert [json.loads(line)["event"] for line in audit.splitlines()] == ["login", "logout"]


def test_main_runs_with_the_real_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(login, "REPOSITORY", tmp_path)
    monkeypatch.setattr(sys, "argv", ["login", REQUEST])
    assert login.main() == 1
    captured = capsys.readouterr()
    assert captured.out == "error: ExtraArgument\n"
    assert captured.err == ""


# --- The snapshot -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ("--reference-db", "elsewhere/ref.sqlite"),
        ("--reference-db", "elsewhere/ref.sqlite", "--keep-raw"),
        ("--keep-raw", "--reference-db", "elsewhere/ref.sqlite"),
    ],
)
def test_another_database_can_be_named(command: Run, argv: tuple[str, ...]) -> None:
    assert command(*argv) == 0
    assert len(snapshot(command, "elsewhere/ref.sqlite").records) > 0
    assert not command.database.exists()
    assert len(command.saved) == (4 if "--keep-raw" in argv else 0)


@pytest.mark.parametrize(
    "argv",
    [
        ("--snapshot",),  # the default now, and no longer a flag
        ("--reference-db",),
        ("--reference-db", REDIRECT),
        ("--reference-db", ""),
        ("--reference-db", "--keep-raw"),
        ("--reference-db", "a.sqlite", "--reference-db", "b.sqlite"),
        ("--keep-raw", "--keep-raw"),
        ("--keep-raw", REQUEST),
        ("--keep-raw=yes",),
    ],
)
def test_other_arguments_are_refused_before_the_prompt(
    command: Run, argv: tuple[str, ...]
) -> None:
    assert command(*argv) == 1
    assert command.terminal.lines == ["error: ExtraArgument"]
    assert command.broker.calls == []


def test_a_missing_link_file_is_refused_before_the_prompt(command: Run) -> None:
    (command.root / "config" / "zerodha-index-links.yaml").unlink()
    assert command() == 1
    assert command.terminal.lines == ["error: LoadError"]
    assert command.broker.calls == []


KEPT = f"no snapshot: {RAW_SAVED}"


def served(command: Run) -> dict[str, bytes]:
    bodies = {}
    for name in EXCHANGES:
        reply = command.broker.replies.get(f"GET /instruments/{name}", (200, dump(name)))
        assert isinstance(reply, tuple)
        bodies[name] = reply[1]
    return bodies


def kept(command: Run) -> dict[str, bytes]:
    return {path.name.split("-")[1]: path.read_bytes() for path in command.saved}


def bad_columns(body: bytes) -> bytes:
    return b"not,the,columns\n"


def no_usable_row(body: bytes) -> bytes:
    return body.replace(b",BFO\r\n", b",X\r\n").replace(b",BFO\n", b",X\n")


def one_row(body: bytes) -> bytes:
    return b"".join(body.splitlines(keepends=True)[:2])


def without_sensex(body: bytes) -> bytes:
    return body.replace(b"202,2,SENSEX,SENSEX", b"202,2,OTHER,OTHER")


@pytest.mark.parametrize(
    ("exchange", "change", "error"),
    [
        ("BFO", bad_columns, "LoadError"),
        ("BFO", no_usable_row, "EmptyExchange"),
        ("NFO", one_row, "CountDropped"),
        ("BSE", without_sensex, "LoadError"),
    ],
)
def test_a_refused_refresh_keeps_the_raw_files_and_the_earlier_snapshot(
    command: Run, exchange: str, change: Callable[[bytes], bytes], error: str
) -> None:
    assert command() == 0
    before = snapshot(command)
    again(command)
    body = change(dump(exchange))
    assert body != dump(exchange)
    command.broker.replies[f"GET /instruments/{exchange}"] = (200, body)
    assert command() == 1
    assert command.terminal.lines[-3:] == [KEPT, f"error: {error}", "state: EXPIRED"]
    assert kept(command) == served(command)
    assert command.broker.calls[-1] == "DELETE /session/token"
    assert snapshot(command) == before


def test_a_failed_download_saves_no_file_and_no_snapshot(command: Run) -> None:
    command.broker.replies["GET /instruments/BFO"] = (500, b"{}")
    assert command("--keep-raw") == 1
    assert "error: TransportError" in command.terminal.lines
    assert KEPT not in command.terminal.lines
    assert command.saved == []
    assert not command.database.exists()


def test_a_failed_refresh_never_overwrites_the_raw_files(command: Run) -> None:
    assert command("--keep-raw") == 0
    before = kept(command)
    again(command, days=0, hours=1)
    command.broker.replies["GET /instruments/BFO"] = (200, b"not,the,columns\n")
    assert command() == 1
    assert f"no snapshot: {RAW_THERE}" in command.terminal.lines
    assert "error: LoadError" in command.terminal.lines
    assert kept(command) == before


def test_raw_files_that_cannot_be_saved_do_not_hide_the_error(command: Run) -> None:
    (command.root / "data").mkdir()
    (command.root / "data" / "samples").write_text("not a folder", encoding="utf-8")
    command.broker.replies["GET /instruments/BFO"] = (200, b"not,the,columns\n")
    assert command() == 1
    lines = command.terminal.lines
    assert lines[-3].startswith("no snapshot: the raw dumps could not be saved (")
    assert lines[-2:] == ["error: LoadError", "state: EXPIRED"]


def test_a_database_that_cannot_be_written_is_reported(command: Run) -> None:
    command.database.mkdir(parents=True)
    assert command() == 1
    assert "error: StorageError" in command.terminal.lines
    assert kept(command) == served(command)
    assert command.broker.calls[-1] == "DELETE /session/token"


@pytest.mark.parametrize("refused", [False, True])
def test_no_file_of_a_snapshot_run_holds_a_secret(command: Run, refused: bool) -> None:
    if refused:
        command.broker.replies["GET /instruments/BFO"] = (200, b"not,the,columns\n")
    assert command() == int(refused)
    for path in command.files():
        body = path.read_bytes()
        for value in (SECRET, REQUEST, ACCESS, REDIRECT, KEY):
            assert value.encode() not in body


# --- Checks on the saved list (P1-4) ----------------------------------------------------


def test_an_expiry_off_the_rule_is_reported_and_the_date_is_kept(command: Run) -> None:
    calendar_files(command.root, weekly="wednesday")
    assert command() == 0
    assert "off the rule: NFO NIFTY 2031-03-06, NFO NIFTY 2031-03-27" in command.terminal.lines
    assert "alert: expiry check: 2 flagged" in logged(command)
    expiries = {r.expiry for r in snapshot(command).records if r.underlying == "NIFTY"}
    assert date(2031, 3, 6) in expiries


def test_without_a_calendar_the_snapshot_is_saved_and_the_check_is_reported_as_not_done(
    command: Run,
) -> None:
    for path in (command.root / "config" / "calendars").glob("*"):
        path.unlink()
    assert command() == 0
    assert "expiry check: not done (CalendarError)" in command.terminal.lines
    assert listed(command) == 13
    assert "alert: expiry check not done: CalendarError" in logged(command)


# --- Skipped days and alerts (P1-4) -----------------------------------------------------


@pytest.mark.parametrize(
    ("days", "found"),
    [
        (1, "none"),
        (
            7,
            "4 (2031-03-04, 2031-03-05, 2031-03-06, 2031-03-07)"
            " (calendar not verified for these days)",
        ),
    ],
)
def test_skipped_trading_days_are_reported(command: Run, days: int, found: str) -> None:
    assert command() == 0
    again(command, days=days)
    assert command() == 0
    assert SINCE + found in command.terminal.lines
    assert ("alert: skipped trading days: 4" in logged(command)) == (days == 7)


def test_skipped_days_without_a_calendar_are_reported_as_not_checked(command: Run) -> None:
    assert command() == 0
    again(command)
    for path in (command.root / "config" / "calendars").glob("*"):
        path.unlink()
    assert command() == 0
    assert "skipped trading days: not checked (CalendarError)" in command.terminal.lines


def test_a_good_run_raises_no_alert(command: Run) -> None:
    assert command() == 0
    assert "alert:" not in logged(command)


@pytest.mark.parametrize(
    ("call", "reply", "error"),
    [
        ("POST /session/token", (500, b"{}"), "LoginFailed"),
        ("GET /instruments/NFO", (500, b"{}"), "TransportError"),
        ("GET /instruments/BFO", (200, b""), "EmptyDownload"),
        ("GET /instruments/BFO", (200, b"not,the,columns\n"), "LoadError"),
    ],
)
def test_a_failed_or_refused_refresh_raises_an_alert(
    command: Run, call: str, reply: tuple[int, bytes], error: str
) -> None:
    command.broker.replies[call] = reply
    assert command() == 1
    assert f"alert: no instrument snapshot: {error}" in logged(command)


@pytest.mark.parametrize(
    ("argv", "typed", "error"),
    [((), "", "BadRedirectInput"), (("--nonsense",), REDIRECT, "ExtraArgument")],
)
def test_a_run_refused_before_any_call_raises_an_alert(
    command: Run, argv: tuple[str, ...], typed: str, error: str
) -> None:
    command.terminal = Terminal(typed)
    assert command(*argv) == 1
    assert f"alert: no instrument snapshot: {error}" in logged(command)


def test_a_failed_logout_after_a_saved_snapshot_is_not_a_missing_snapshot(command: Run) -> None:
    command.broker.replies["DELETE /session/token"] = (500, b"{}")
    assert command() == 1
    assert "no instrument snapshot" not in logged(command)
