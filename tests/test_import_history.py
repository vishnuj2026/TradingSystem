"""The history probe and fetch, P2-6 step A. A fake broker with made-up candles stands in for the
network; the real transport, session manager and Zerodha provider run. No test touches the network.
"""

from __future__ import annotations

import asyncio
import json
import ssl
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from tests.test_login_tool import (
    ACCESS,
    ENVIRON,
    KEY,
    REDIRECT,
    REQUEST,
    SECRET,
    Reply,
    Terminal,
    dump,
    logging_restored,  # noqa: F401  (autouse fixture)
)
from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.interfaces import TimerHandle
from trading.instruments import refresh
from trading.instruments.loaders.zerodha import EXCHANGES, load_index_links
from trading.storage.sqlite import SqliteInstrumentStore
from trading.tools import import_history

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2031, 3, 3, 8, 0, tzinfo=EXCHANGE_TZ)  # a Monday
TODAY = NOW.date()
YESTERDAY = TODAY - timedelta(days=1)
NIFTY, VIX, SENSEX = "102", "105", "202"  # the tokens of the made-up NSE and BSE dumps
START = date(2030, 6, 3)  # the fake broker holds nothing older


class SteppingClock(SimClock):
    """Moves to a rate limiter's timer as soon as it is set, so that the wait ends."""

    def call_at(
        self, ts: datetime, fn: Callable[[], None], *, critical: bool = False
    ) -> TimerHandle:
        handle = super().call_at(ts, fn, critical=critical)
        if critical:
            asyncio.get_running_loop().call_soon(lambda: self.advance_to(max(ts, self.now())))
        return handle


def candles(start: date, end: date) -> list[list[object]]:
    """Three made-up candles on each weekday."""
    rows: list[list[object]] = []
    day = start
    while day <= end:
        if day.weekday() < 5:
            rows += [
                [f"{day.isoformat()}T{time}:00+0530", 100.05, 101, 99.5, 100.5, 0]
                for time in ("09:15", "09:16", "15:29")
            ]
        day += timedelta(days=1)
    return rows


class Broker:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.asked: list[tuple[str, date, date]] = []  # token, from, to
        self.history = {NIFTY: START, VIX: START, SENSEX: START}
        self.max_days = 10_000  # a longer range gets a client error
        self.keeps_days = 10_000  # a longer range is silently cut to its newest part
        self.replies: dict[int, tuple[int, bytes] | BaseException] = {}  # by candle request
        self.hole: tuple[date, date] | None = None  # days it has no candles for

    def __call__(self, host: str, timeout: float, context: ssl.SSLContext) -> Connection:
        assert host == "api.kite.trade"
        return Connection(self)

    def answer(self, method: str, url: str) -> Reply:
        path, _, query = url.partition("?")
        self.calls.append(f"{method} {path}")
        if not path.startswith("/instruments/historical/"):
            data: object = True
            if path == "/session/token" and method == "POST":
                data = {"access_token": ACCESS}
            return Reply(200, json.dumps({"status": "success", "data": data}).encode())
        token, interval = path.split("/")[3:]
        assert interval == "minute"
        values = {name: items[0] for name, items in parse_qs(query).items()}
        assert set(values) == {"from", "to"}
        assert values["from"].endswith(" 00:00:00") and values["to"].endswith(" 23:59:59")
        start, end = (date.fromisoformat(values[name][:10]) for name in ("from", "to"))
        self.asked.append((token, start, end))
        reply = self.replies.get(len(self.asked))
        if isinstance(reply, BaseException):
            raise reply
        if reply is not None:
            return Reply(*reply)
        days = (end - start).days + 1
        if days > self.max_days:
            return Reply(400, b'{"status": "error", "error_type": "InputException"}')
        start = max(start, self.history[token], end - timedelta(days=self.keeps_days - 1))
        return Reply(200, body(start, end, self.hole))


def body(start: date, end: date, hole: tuple[date, date] | None = None) -> bytes:
    rows = [
        row
        for row in candles(start, end)
        if hole is None or not hole[0] <= date.fromisoformat(str(row[0])[:10]) <= hole[1]
    ]
    return json.dumps({"status": "success", "data": {"candles": rows}}).encode()


class Connection:
    def __init__(self, broker: Broker) -> None:
        self._broker = broker
        self._reply: Reply | None = None

    def set_debuglevel(self, level: int) -> None:
        assert level == 0

    def request(
        self, method: str, url: str, body: bytes | None, headers: dict[str, str]
    ) -> None:
        self._reply = self._broker.answer(method, url)

    def getresponse(self) -> Reply:
        assert self._reply is not None
        return self._reply

    def close(self) -> None:
        pass


class Run:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.broker = Broker()
        self.terminal = Terminal()
        self.environ: dict[str, str] = dict(ENVIRON)
        self.now = NOW

    def __call__(self, *argv: str) -> int:
        async def go() -> int:
            clock = SteppingClock(self.now, lambda *_: None, lambda: False, lambda: None)
            return await import_history.run(
                argv,
                environ=self.environ,
                terminal=self.terminal,
                clock=clock,
                root=self.root,
                connect_http=self.broker,
            )

        return asyncio.run(go())

    def again(self) -> None:
        self.broker = Broker()
        self.terminal = Terminal()

    @property
    def output(self) -> str:
        return "\n".join(self.terminal.lines)

    @property
    def history(self) -> Path:
        return self.root / "data" / "history" / "zerodha"

    def saved(self, index: str) -> list[tuple[date, date]]:
        names = sorted(path.stem for path in (self.history / "minute" / index).glob("*.json"))
        return [(date.fromisoformat(n[:10]), date.fromisoformat(n[11:])) for n in names]

    def proven(self, nifty: int = 30, vix: int = 30, sensex: int = 30) -> None:
        """As a finished probe leaves it."""
        self.history.mkdir(parents=True, exist_ok=True)
        days = {"NIFTY50": nifty, "INDIAVIX": vix, "SENSEX": sensex}
        (self.history / "probe.json").write_text(
            json.dumps({"largest_range_days": days}), encoding="utf-8"
        )


def database(root: Path, *, without: str = "") -> None:
    dumps = {exchange: dump(exchange) for exchange in EXCHANGES}
    if without:
        lines = dumps["NSE"].splitlines(keepends=True)
        dumps["NSE"] = b"".join(line for line in lines if without.encode() not in line)
    links = load_index_links(ROOT / "config" / "zerodha-index-links.yaml")
    store = SqliteInstrumentStore(root / "data" / "reference" / "instruments.sqlite")
    refresh.refresh(dumps, NOW, links, store)


@pytest.fixture
def command(tmp_path: Path) -> Run:
    database(tmp_path)
    return Run(tmp_path)


def contiguous(windows: list[tuple[date, date]]) -> bool:
    """No gap and no overlap."""
    return all(
        later[0] == earlier[1] + timedelta(days=1)
        for earlier, later in zip(windows, windows[1:], strict=False)
    )


def requests(broker: Broker, token: str) -> list[tuple[date, date]]:
    return sorted((start, end) for asked, start, end in broker.asked if asked == token)


def assert_logged_out(command: Run) -> None:
    assert command.broker.calls[-1] == "DELETE /session/token"
    assert command.terminal.lines[-1] == "state: EXPIRED"


def assert_nothing_secret(command: Run) -> None:
    texts = [command.output.replace(f"api_key={KEY}", "")]
    texts += [
        path.read_bytes().decode("latin-1")
        for path in command.root.rglob("*")
        if path.is_file()
    ]
    for text in texts:
        for secret in (SECRET, REQUEST, ACCESS, "api.kite.trade"):
            assert secret not in text
        assert KEY not in text
    assert command.output.count("http") == 1  # the login page line


# --- The probe --------------------------------------------------------------------------


def test_the_probe_reports_what_it_saw(command: Run) -> None:
    command.broker.history[VIX] = date(2019, 1, 1)
    assert command("probe") == 0
    lines = command.terminal.lines
    assert lines[:4] == [
        f"login page: https://kite.zerodha.com/connect/login?v=3&api_key={KEY}",
        "redirect URL or request token (hidden): ",
        "state: VALID",
        "expires: 2031-03-04 06:00 IST",
    ]
    assert (
        "NIFTY50 last 7 days: 15 candles on 5 days, times of day 09:15 to 15:29, "
        "volume not zero: no, values per candle: 6"
    ) in lines
    assert (
        "NIFTY50 30 days in one request: the whole range, 2031-02-03 to 2031-02-28" in lines
    )
    assert "NIFTY50 365 days in one request: not the whole range, 2030-06-03 to 2031-02-28" in lines
    assert "NIFTY50 largest range proven: 180 days" in lines
    assert "INDIAVIX largest range proven: 365 days" in lines
    assert "NIFTY50 1 year ago: no candles" in lines
    assert "INDIAVIX 1 year ago: 15 candles from 2030-02-25" in lines
    assert_logged_out(command)
    assert_nothing_secret(command)
    summary = json.loads((command.history / "probe.json").read_text(encoding="utf-8"))
    assert summary == {"largest_range_days": {"NIFTY50": 180, "INDIAVIX": 365, "SENSEX": 180}}


def test_the_probe_saves_each_response_unchanged(command: Run) -> None:
    command("probe")
    saved = sorted(command.history.glob("probe/*/*.json"))
    assert len(saved) == len(command.broker.asked)
    first = command.history / "probe" / saved[0].parent.name / "NIFTY50_2031-02-24_2031-03-02.json"
    assert first.read_bytes() == body(date(2031, 2, 24), YESTERDAY)
    assert not (command.history / "minute").exists()


def test_the_probe_stops_trying_longer_ranges_at_a_failure(command: Run) -> None:
    command.broker.max_days = 60
    assert command("probe") == 0
    assert "NIFTY50 90 days in one request: failed (TransportError)" in command.terminal.lines
    assert "NIFTY50 largest range proven: 60 days" in command.terminal.lines
    spans = {(end - start).days + 1 for _, start, end in command.broker.asked}
    assert spans == {7, 30, 60, 90}


def test_a_silently_cut_range_is_not_proven(command: Run) -> None:
    command.broker.keeps_days = 45
    command("probe")
    assert "NIFTY50 largest range proven: 30 days" in command.terminal.lines


def test_a_probe_without_candles_fails(command: Run) -> None:
    command.broker.history = {NIFTY: TODAY, VIX: START}
    assert command("probe") == 1
    assert "NIFTY50 last 7 days: no candles" in command.terminal.lines
    assert "NIFTY50 largest range proven: 0 days" in command.terminal.lines
    assert_logged_out(command)


@pytest.mark.parametrize(
    ("oldest", "said"),
    [(date(2031, 2, 6), "the whole range"), (date(2031, 2, 7), "not the whole range")],
)
def test_a_whole_range_may_start_five_days_late_and_no_more(
    command: Run, oldest: date, said: str
) -> None:
    command.broker.history[NIFTY] = oldest  # the 30 day window starts on 2031-02-01
    command("probe")
    line = f"NIFTY50 30 days in one request: {said}, {oldest} to 2031-02-28"
    assert line in command.terminal.lines


# --- The fetch --------------------------------------------------------------------------


def test_the_fetch_goes_back_until_there_is_nothing_older(command: Run) -> None:
    command.proven()
    assert command("fetch") == 0
    for token, name in ((NIFTY, "NIFTY50"), (VIX, "INDIAVIX"), (SENSEX, "SENSEX")):
        windows = requests(command.broker, token)
        assert command.saved(name) == windows
        assert contiguous(windows)
        assert windows[-1][1] == YESTERDAY
        assert all((end - start).days + 1 == 30 for start, end in windows)
        assert windows[0][1] <= START - timedelta(days=30)  # 60 days without a candle
        assert windows[0][0] > START - timedelta(days=120)
    newest = command.saved("NIFTY50")[-1]
    path = command.history / "minute" / "NIFTY50" / f"{newest[0]}_{newest[1]}.json"
    assert path.read_bytes() == body(*newest)
    assert_logged_out(command)
    assert_nothing_secret(command)
    count = len(candles(START, YESTERDAY))
    assert (
        f"NIFTY50: {count} candles saved, the oldest on 2030-06-03, warnings: 0"
        in command.terminal.lines
    )
    assert "warning:" not in command.output  # the oldest range starts late, as expected


LATE = (
    "warning: NIFTY50: the request from 2030-12-31 to 2031-01-29 has its first candle on "
    "2031-01-06, 6 days after the start"
)


def test_a_late_first_candle_is_warned_of_and_counted(command: Run) -> None:
    command.proven()
    command.broker.hole = (date(2030, 12, 31), date(2031, 1, 3))
    argv = ("fetch", "--from", "2030-11-01", "--to", "2031-02-28")
    assert command(*argv) == 0
    assert LATE in command.terminal.lines
    assert command.output.count("warning: NIFTY50") == 1
    assert ", warnings: 1" in command.output

    command.again()  # from the saved files
    command(*argv)
    assert command.broker.asked == []
    assert LATE in command.terminal.lines


def test_five_days_are_not_warned_of(command: Run) -> None:
    command.proven()
    command.broker.hole = (date(2031, 1, 1), date(2031, 1, 3))  # the next candle is on the 6th
    assert command("fetch", "--from", "2030-11-01", "--to", "2031-03-01") == 0
    assert "warning:" not in command.output


def test_a_range_without_candles_between_others_is_warned_of(command: Run) -> None:
    command.proven()
    command.broker.hole = (date(2030, 12, 31), date(2031, 1, 29))
    assert command("fetch", "--from", "2030-11-01", "--to", "2031-02-28") == 0
    assert (
        "warning: NIFTY50: the request from 2030-12-31 to 2031-01-29 has no candles"
        in command.terminal.lines
    )
    assert ", warnings: 1" in command.output


def test_each_index_uses_its_own_proven_range(command: Run) -> None:
    command.proven(nifty=60, vix=7)
    command("fetch", "--from", "2031-01-01", "--to", "2031-02-28")
    for token, days in ((NIFTY, 59), (VIX, 7)):
        windows = requests(command.broker, token)
        assert contiguous(windows)
        assert windows[0][0] == date(2031, 1, 1) and windows[-1][1] == date(2031, 2, 28)
        assert max((end - start).days + 1 for start, end in windows) == days


def test_a_failed_request_keeps_what_was_saved_and_can_be_resumed(command: Run) -> None:
    command.proven()
    command.broker.replies[3] = (500, b"{}")
    assert command("fetch", "--from", "2030-11-01") == 1
    assert len(command.saved("NIFTY50")) == 2
    assert command.saved("INDIAVIX")  # the other index is still fetched
    assert (
        "NIFTY50: the request for 2030-12-03 to 2031-01-01 failed (TransportError); "
        "run the same command again to go on"
    ) in command.terminal.lines
    assert_logged_out(command)
    first = requests(command.broker, NIFTY)[:]

    command.again()
    command.now += timedelta(days=2)
    assert command("fetch", "--from", "2030-11-01") == 0
    resumed = requests(command.broker, NIFTY)
    assert not set(resumed) & set(first[1:])
    windows = command.saved("NIFTY50")
    assert contiguous(windows)
    assert windows[0][0] == date(2030, 11, 1)
    assert windows[-1][1] == command.now.date() - timedelta(days=1)


def test_a_finished_fetch_asks_nothing_again(command: Run) -> None:
    command.proven()
    command("fetch")
    command.again()
    assert command("fetch") == 0
    assert command.broker.asked == []
    assert_logged_out(command)


def test_a_rejected_session_stops_the_fetch(command: Run) -> None:
    command.proven()
    command.broker.replies[2] = (403, b'{"error_type": "TokenException"}')
    assert command("fetch") == 1
    assert len(command.broker.asked) == 2
    assert "NIFTY50: the request for" in command.output
    assert "SessionRejected" in command.output
    assert_logged_out(command)


def test_an_interrupt_still_logs_out(command: Run) -> None:
    command.proven()
    command.broker.replies[2] = KeyboardInterrupt()
    assert command("fetch") == 1
    assert len(command.saved("NIFTY50")) == 1
    assert_logged_out(command)


def test_an_answer_that_is_not_understood_is_kept_aside(command: Run) -> None:
    command.proven()
    command.broker.replies[1] = (200, b'{"status": "success", "data": {}}')
    assert command("fetch", "--from", "2031-02-01") == 1
    assert "UnexpectedResponse" in command.output
    assert command.saved("NIFTY50") == []  # it does not count as fetched
    kept = list((command.history / "minute" / "NIFTY50").glob("*.unexpected"))
    assert [path.read_bytes() for path in kept] == [b'{"status": "success", "data": {}}']


# --- Refused before anything is sent ----------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["download"],
        ["probe", "--from", "2031-01-01"],
        ["fetch", "--from"],
        ["fetch", "--from", "not-a-date"],
        ["fetch", "--to", "2031-03-03"],  # today is not complete
        ["fetch", "--from", "2031-02-02", "--to", "2031-02-01"],
        ["fetch", REDIRECT],
    ],
)
def test_bad_arguments(command: Run, argv: list[str]) -> None:
    command.proven()
    assert command(*argv) == 1
    assert command.terminal.lines == ["error: BadArguments"]
    assert command.broker.calls == []


def test_a_fetch_needs_a_probe(command: Run) -> None:
    assert command("fetch") == 1
    assert command.terminal.lines == ["error: NoProbe"]
    assert command.broker.calls == []


def test_an_index_with_nothing_proven_is_skipped(command: Run) -> None:
    command.proven(vix=0)
    assert command("fetch", "--from", "2031-02-01") == 1
    assert "INDIAVIX: skipped, the probe proved no range" in command.terminal.lines
    assert {token for token, _, _ in command.broker.asked} == {NIFTY, SENSEX}


def test_a_probe_from_before_an_index_was_added_is_not_enough(command: Run) -> None:
    command.history.mkdir(parents=True)
    (command.history / "probe.json").write_text(
        json.dumps({"largest_range_days": {"NIFTY50": 60, "INDIAVIX": 60}}), encoding="utf-8"
    )
    assert command("fetch") == 1
    assert command.terminal.lines == ["error: NoProbe"]
    assert command.broker.calls == []


def test_an_index_missing_from_the_database(tmp_path: Path) -> None:
    database(tmp_path, without="INDIA VIX")
    command = Run(tmp_path)
    assert command("probe") == 1
    assert command.terminal.lines == ["error: IndexNotInDatabase"]
    assert command.broker.calls == []


def test_without_a_database(tmp_path: Path) -> None:
    command = Run(tmp_path)
    assert command("probe") == 1
    assert command.terminal.lines == ["error: StorageError"]
    assert command.broker.calls == []


def test_a_trading_variable_is_refused(command: Run) -> None:
    command.environ["TRADING_ZERODHA_API_KEY"] = "made-up"
    assert command("probe") == 1
    assert command.terminal.lines == ["error: TradingVariableSet"]
    assert command.broker.calls == []


def test_a_failed_login_saves_nothing(command: Run) -> None:
    command.terminal = Terminal("not a token?")
    assert command("probe") == 1
    assert command.broker.calls == []
    assert command.terminal.lines[-1] == "error: BadRedirectInput"
    assert not command.history.exists()
