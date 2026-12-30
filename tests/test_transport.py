"""The thin Kite transport: allow-list, limits, TLS, stream settings and secrets (card P1-5).

No test leaves the machine. HTTP is faked; the websockets library settings are tried against
servers on the loopback address.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import ssl
import traceback
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any

import pytest
from websockets.asyncio.client import connect as library_connect
from websockets.asyncio.server import ServerConnection, serve

from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.events import Event, SystemAlert
from trading.core.interfaces import (
    CandleInterval,
    EventBus,
    MarketDataTransport,
    QuoteKind,
    RateLimited,
    RequestRefused,
    SecretNotFound,
    SecretsProvider,
    SessionManager,
    SessionRejected,
    StreamMode,
    TransportError,
)
from trading.core.models import Session
from trading.core.types import BrokerName, SessionState, Severity
from trading.sessions import transport
from trading.sessions.transport import (
    KiteMarketData,
    KiteSessionCalls,
    RateLimits,
    check_allowed,
)

NOW = datetime(2031, 3, 3, 10, 0, tzinfo=EXCHANGE_TZ)
KEY = "fakekey-000111"
TOKEN = "faketoken-222333"
ZERODHA = BrokerName("zerodha")


def make_clock() -> SimClock:
    return SimClock(NOW, lambda *_: None, lambda: False, lambda: None)


class Bus(EventBus):
    def __init__(self) -> None:
        self.events: list[Event] = []

    def publish(self, event: Event) -> None:
        self.events.append(event)

    def subscribe(self, event_type: Any, handler: Any, *, critical: bool = False) -> None:
        raise NotImplementedError


class Secrets(SecretsProvider):
    def __init__(self) -> None:
        self.asked: list[str] = []

    def get(self, name: str) -> str:
        self.asked.append(name)
        if name != "DATA_ZERODHA_API_KEY":
            raise SecretNotFound(f"secret {name!r} is not set")
        return KEY


class Sessions(SessionManager):
    def __init__(self, token: str = TOKEN) -> None:
        self.token = token
        self.checked = 0

    def session(self, broker: BrokerName) -> Session:
        return Session(broker, NOW + timedelta(hours=8), self.token)

    def ensure_valid(self, broker: BrokerName) -> None:
        self.checked += 1

    def health(self, broker: BrokerName) -> SessionState:
        return SessionState.VALID

    def on_session_renewed(self, callback: Callable[[BrokerName], None]) -> None:
        raise NotImplementedError


class Response:
    def __init__(self, status: int = 200, body: bytes = b"{}", location: str = "") -> None:
        self.status = status
        self.body = body
        self.location = location

    def read(self, amount: int) -> bytes:
        chunk, self.body = self.body[:amount], self.body[amount:]
        return chunk


class Http:
    """A connection factory that records everything and answers from a list."""

    def __init__(self, *responses: Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[tuple[str, str, str, bytes | None, dict[str, str]]] = []
        self.settings: list[tuple[str, float, ssl.SSLContext]] = []
        self.debuglevels: list[int] = []
        self.closed = 0

    def __call__(self, host: str, timeout: float, context: ssl.SSLContext) -> Any:
        self.settings.append((host, timeout, context))
        factory = self

        class Connection:
            def set_debuglevel(self, level: int) -> None:
                factory.debuglevels.append(level)

            def request(
                self, method: str, path: str, body: bytes | None, headers: dict[str, str]
            ) -> None:
                factory.requests.append((host, method, path, body, headers))
                if factory.responses and isinstance(factory.responses[0], Exception):
                    error = factory.responses.pop(0)
                    assert isinstance(error, Exception)
                    raise error

            def getresponse(self) -> Response:
                if not factory.responses:
                    return Response()
                answer = factory.responses.pop(0)
                assert isinstance(answer, Response)
                return answer

            def close(self) -> None:
                factory.closed += 1

        return Connection()


class Socket:
    def __init__(self, incoming: Sequence[bytes | str | Exception] = ()) -> None:
        self.incoming = list(incoming)
        self.sent: list[str] = []
        self.closed = False

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def recv(self) -> bytes | str:
        item = self.incoming.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self) -> None:
        self.closed = True


class Streams:
    def __init__(self, socket: Socket | None = None, error: Exception | None = None) -> None:
        self.socket = socket or Socket()
        self.error = error
        self.opened: list[tuple[str, ssl.SSLContext]] = []

    async def __call__(self, url: str, context: ssl.SSLContext) -> Socket:
        self.opened.append((url, context))
        if self.error:
            raise self.error
        return self.socket


class Setup:
    def __init__(
        self, *responses: Response | Exception, streams: Streams | None = None, token: str = TOKEN
    ) -> None:
        self.clock = make_clock()
        self.bus = Bus()
        self.http = Http(*responses)
        self.streams = streams or Streams()
        self.sessions = Sessions(token)
        self.secrets = Secrets()
        self.limits = RateLimits(self.clock)
        self.data = KiteMarketData(
            sessions=self.sessions,
            secrets=self.secrets,
            clock=self.clock,
            bus=self.bus,
            limits=self.limits,
            connect_http=self.http,
            connect_stream=self.streams,
        )
        self.calls = KiteSessionCalls(
            clock=self.clock, bus=self.bus, limits=self.limits, connect_http=self.http
        )


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


START = datetime(2031, 3, 3, 9, 15, tzinfo=EXCHANGE_TZ)
END = datetime(2031, 3, 3, 15, 30, tzinfo=EXCHANGE_TZ)


# --- The allow-list ---------------------------------------------------------------------

ALLOWED_REQUESTS = [
    ("GET", "https://api.kite.trade/instruments"),
    ("GET", "https://api.kite.trade/instruments/NSE"),
    ("GET", "https://api.kite.trade/instruments/BSE"),
    ("GET", "https://api.kite.trade/instruments/NFO"),
    ("GET", "https://api.kite.trade/instruments/BFO"),
    ("GET", "https://api.kite.trade/quote?i=NSE%3AINFY&i=NSE%3ANIFTY+50"),
    ("GET", "https://api.kite.trade/quote/ohlc?i=NSE%3AINFY"),
    ("GET", "https://api.kite.trade/quote/ltp?i=NSE%3AINFY"),
    *[
        ("GET", f"https://api.kite.trade/instruments/historical/408065/{interval}?from=a&to=b")
        for interval in CandleInterval
    ],
    ("GET", "https://api.kite.trade/instruments/historical/1/day?from=a&to=b&continuous=1&oi=1"),
    ("GET", "wss://ws.kite.trade?api_key=a&access_token=b"),
    ("GET", "wss://ws.kite.trade/?api_key=a&access_token=b"),
    ("POST", "https://api.kite.trade/session/token"),
    ("DELETE", "https://api.kite.trade/session/token?api_key=a&access_token=b"),
    ("GET", "https://api.kite.trade/user/profile"),
]


@pytest.mark.parametrize(("method", "url"), ALLOWED_REQUESTS)
def test_every_row_of_the_table_is_allowed(method: str, url: str) -> None:
    check_allowed(method, url)


ORDER_PATHS = [
    ("POST", "/orders/regular"),
    ("PUT", "/orders/regular/1"),
    ("DELETE", "/orders/regular/1"),
    ("GET", "/orders"),
    ("POST", "/gtt/triggers"),
    ("PUT", "/gtt/triggers/1"),
    ("DELETE", "/gtt/triggers/1"),
    ("POST", "/alerts"),
    ("PUT", "/alerts/abc"),
    ("DELETE", "/alerts"),
    ("PUT", "/portfolio/positions"),
    ("GET", "/portfolio/positions"),
    ("POST", "/portfolio/holdings/authorise"),
    ("POST", "/mf/orders"),
    ("DELETE", "/mf/orders/1"),
    ("POST", "/mf/sips"),
    ("PUT", "/mf/sips/1"),
    ("DELETE", "/mf/sips/1"),
]


@pytest.mark.parametrize(("method", "path"), ORDER_PATHS)
def test_every_order_path_is_refused(method: str, path: str) -> None:
    with pytest.raises(RequestRefused):
        check_allowed(method, f"https://api.kite.trade{path}")


@pytest.mark.parametrize(
    ("method", "url"),
    [
        # method
        ("POST", "https://api.kite.trade/quote?i=a"),
        ("DELETE", "https://api.kite.trade/instruments"),
        ("GET", "https://api.kite.trade/session/token"),
        ("get", "https://api.kite.trade/instruments"),
        ("POST", "wss://ws.kite.trade?api_key=a&access_token=b"),
        # host, port, user name
        ("GET", "https://api.kite.trade.example.com/instruments"),
        ("GET", "https://kite.zerodha.com/instruments"),
        ("GET", "https://api.kite.trade:443/instruments"),
        ("GET", "https://user@api.kite.trade/instruments"),
        ("GET", "https://API.kite.trade/instruments"),
        ("GET", "https://api.kite.trade\\@example.com/instruments"),
        # scheme
        ("GET", "http://api.kite.trade/instruments"),
        ("GET", "HTTPS://api.kite.trade/instruments"),
        ("GET", "ws://ws.kite.trade?api_key=a&access_token=b"),
        ("GET", "https://ws.kite.trade?api_key=a&access_token=b"),
        ("GET", "wss://api.kite.trade/quote?i=a"),
        ("GET", "//api.kite.trade/instruments"),
        # query key
        ("GET", "https://api.kite.trade/instruments?i=a"),
        ("GET", "https://api.kite.trade/quote?i=a&x=b"),
        ("GET", "https://api.kite.trade/quote?%69=a"),
        ("POST", "https://api.kite.trade/session/token?api_key=a"),
        ("GET", "wss://ws.kite.trade?api_key=a&access_token=b&user=c"),
        # path
        ("GET", "https://api.kite.trade/instruments/MCX"),
        ("GET", "https://api.kite.trade/instruments/NSE/extra"),
        ("GET", "https://api.kite.trade/instruments/"),
        ("GET", "https://api.kite.trade/quote/ltp/more?i=a"),
        ("GET", "https://api.kite.trade/instruments/historical/abc/day"),
        ("GET", "https://api.kite.trade/instruments/historical/1/2minute"),
        ("GET", "https://api.kite.trade/instruments/historical/1/day/x"),
        ("GET", "https://api.kite.trade/quote/../orders"),
        ("GET", "https://api.kite.trade/instruments/historical/../../orders/day"),
        ("GET", "https://api.kite.trade/quote%2F..%2Forders"),
        ("GET", "https://api.kite.trade/%71uote?i=a"),
        ("GET", "https://api.kite.trade/quote;x?i=a"),
        ("GET", "https://api.kite.trade//quote?i=a"),
        ("GET", "wss://ws.kite.trade/orders?api_key=a&access_token=b"),
        # fragment and control characters
        ("GET", "https://api.kite.trade/instruments#x"),
        ("GET", "https://api.kite.trade/instruments\n"),
        ("GET", "https://api.kite.trade/instru\tments"),
        ("GET", " https://api.kite.trade/instruments"),
    ],
)
def test_anything_else_is_refused(method: str, url: str) -> None:
    with pytest.raises(RequestRefused) as refused:
        check_allowed(method, url)
    assert "kite" not in str(refused.value)


@pytest.mark.parametrize(
    "call",
    [
        lambda data: data.instruments("MCX"),
        lambda data: data.instruments("NSE/../../orders"),
        lambda data: data.instruments("NSE?i=1"),
        lambda data: data.candles("1/../../orders", CandleInterval.DAY, START, END),
    ],
)
def test_a_refused_call_sends_nothing_and_raises_an_alert(
    call: Callable[[MarketDataTransport], Any],
) -> None:
    setup = Setup()
    with pytest.raises(RequestRefused):
        run(call(setup.data))
    assert setup.http.requests == []
    (alert,) = setup.bus.events
    assert isinstance(alert, SystemAlert)
    assert alert.severity is Severity.CRITICAL


def test_the_check_runs_immediately_before_every_send(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(method: str, url: str) -> None:
        raise RequestRefused("refused by the test")

    monkeypatch.setattr(transport, "check_allowed", refuse)
    setup = Setup()
    for call in (
        lambda: run(setup.data.instruments()),
        lambda: run(setup.data.open_stream()),
        lambda: setup.calls.profile(KEY, TOKEN),
        lambda: setup.calls.logout(KEY, TOKEN),
        lambda: setup.calls.exchange_token(KEY, "r", "c"),
    ):
        with pytest.raises(RequestRefused):
            call()
    assert setup.http.requests == []
    assert setup.streams.opened == []


# --- What is sent -----------------------------------------------------------------------


def test_data_calls_send_the_documented_requests() -> None:
    setup = Setup()

    async def calls() -> None:
        await setup.data.instruments()
        await setup.data.instruments("NFO")
        await setup.data.quotes(QuoteKind.FULL, ["NSE:INFY", "NSE:NIFTY 50"])
        await setup.data.quotes(QuoteKind.OHLC, ["NSE:INFY"])
        await setup.data.quotes(QuoteKind.LTP, ["NSE:INFY"])
        await setup.data.candles("408065", CandleInterval.MINUTE_5, START, END)

    async def paced() -> None:
        task = asyncio.create_task(calls())
        for _ in range(10):
            while not task.done() and setup.clock.next_due() is None:
                await asyncio.sleep(0)
            if task.done():
                break
            setup.clock.advance_to(setup.clock.next_due() or NOW)
        await task

    run(paced())
    sent = [(method, path) for _, method, path, _, _ in setup.http.requests]
    assert sent == [
        ("GET", "/instruments"),
        ("GET", "/instruments/NFO"),
        ("GET", "/quote?i=NSE%3AINFY&i=NSE%3ANIFTY+50"),
        ("GET", "/quote/ohlc?i=NSE%3AINFY"),
        ("GET", "/quote/ltp?i=NSE%3AINFY"),
        (
            "GET",
            "/instruments/historical/408065/5minute"
            "?from=2031-03-03+09%3A15%3A00&to=2031-03-03+15%3A30%3A00",
        ),
    ]
    host, _, _, body, headers = setup.http.requests[0]
    assert host == "api.kite.trade"
    assert body is None
    assert headers == {"X-Kite-Version": "3", "Authorization": f"token {KEY}:{TOKEN}"}
    assert setup.http.closed == len(sent)


def test_continuous_and_open_interest_are_sent_only_when_asked() -> None:
    setup = Setup()
    run(
        setup.data.candles(
            "1", CandleInterval.DAY, START, END, continuous=True, open_interest=True
        )
    )
    assert setup.http.requests[0][2].endswith("&continuous=1&oi=1")


def test_candle_times_are_sent_in_indian_time_and_must_be_aware() -> None:
    setup = Setup()
    run(setup.data.candles("1", CandleInterval.DAY, START.astimezone(tz=None), END))
    assert "from=2031-03-03+09%3A15%3A00" in setup.http.requests[0][2]
    with pytest.raises(ValueError):
        run(setup.data.candles("1", CandleInterval.DAY, START.replace(tzinfo=None), END))


def test_only_data_secrets_are_read() -> None:
    setup = Setup()
    run(setup.data.instruments())
    run(setup.data.open_stream())
    assert set(setup.secrets.asked) == {"DATA_ZERODHA_API_KEY"}


def test_the_session_calls_send_the_documented_requests() -> None:
    setup = Setup()
    setup.calls.exchange_token("k", "r", "c")
    setup.calls.logout("k", "t")
    setup.calls.profile("k", "t")
    exchange, logout, profile = setup.http.requests
    assert exchange[1:4] == ("POST", "/session/token", b"api_key=k&request_token=r&checksum=c")
    assert exchange[4] == {
        "X-Kite-Version": "3",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    assert logout[1:3] == ("DELETE", "/session/token?api_key=k&access_token=t")
    assert logout[4] == {"X-Kite-Version": "3"}
    assert profile[1:3] == ("GET", "/user/profile")
    assert profile[4]["Authorization"] == "token k:t"


# --- Key limits (500 full, 1000 OHLC and LTP) -------------------------------------------


@pytest.mark.parametrize(
    ("kind", "limit"), [(QuoteKind.FULL, 500), (QuoteKind.OHLC, 1000), (QuoteKind.LTP, 1000)]
)
def test_the_key_limit_of_each_quote_call_is_enforced(kind: QuoteKind, limit: int) -> None:
    setup = Setup()
    run(setup.data.quotes(kind, ["NSE:INFY"] * limit))
    assert len(setup.http.requests) == 1
    for keys in (["NSE:INFY"] * (limit + 1), []):
        with pytest.raises(RequestRefused):
            run(setup.data.quotes(kind, keys))
    assert len(setup.http.requests) == 1


def test_a_stream_message_is_limited_to_3000_tokens() -> None:
    setup = Setup()

    async def scenario() -> None:
        stream = await setup.data.open_stream()
        await stream.subscribe(["1"] * 3000)
        with pytest.raises(RequestRefused):
            await stream.subscribe(["1"] * 3001)

    run(scenario())
    assert len(setup.streams.socket.sent) == 1


# --- Response caps, timeouts, statuses --------------------------------------------------


@pytest.mark.parametrize(
    ("call", "cap"),
    [
        (lambda s: run(s.data.instruments()), 32 * 1024 * 1024),
        (lambda s: run(s.data.quotes(QuoteKind.FULL, ["a"])), 4 * 1024 * 1024),
        (lambda s: run(s.data.quotes(QuoteKind.OHLC, ["a"])), 1024 * 1024),
        (lambda s: run(s.data.quotes(QuoteKind.LTP, ["a"])), 1024 * 1024),
        (
            lambda s: run(s.data.candles("1", CandleInterval.DAY, START, END)),
            8 * 1024 * 1024,
        ),
        (lambda s: s.calls.profile("k", "t"), 64 * 1024),
        (lambda s: s.calls.exchange_token("k", "r", "c"), 64 * 1024),
        (lambda s: s.calls.logout("k", "t"), 64 * 1024),
    ],
)
def test_each_call_caps_its_response(call: Callable[[Setup], Any], cap: int) -> None:
    call(Setup(Response(body=b"x" * cap)))
    with pytest.raises(TransportError, match="too large"):
        call(Setup(Response(body=b"x" * (cap + 1))))


def test_every_call_has_a_timeout() -> None:
    setup = Setup()
    run(setup.data.instruments())
    run(setup.data.quotes(QuoteKind.LTP, ["a"]))
    run(setup.data.candles("1", CandleInterval.DAY, START, END))
    setup.calls.profile("k", "t")
    setup.calls.logout("k", "t")
    setup.calls.exchange_token("k", "r", "c")
    assert len(setup.http.settings) == 6
    assert all(0 < timeout <= 30 for _, timeout, _ in setup.http.settings)


@pytest.mark.parametrize(
    "error", [TimeoutError("t"), OSError("o"), http.client.HTTPException("h")]
)
def test_a_library_error_becomes_our_own_without_a_chain(error: Exception) -> None:
    setup = Setup(error)
    with pytest.raises(TransportError) as failed:
        run(setup.data.instruments())
    assert failed.value.__cause__ is None
    assert failed.value.__context__ is None
    assert setup.http.closed == 1


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_an_error_and_is_not_followed(status: int) -> None:
    setup = Setup(Response(status, location="https://example.com/steal"))
    with pytest.raises(TransportError, match="redirect"):
        run(setup.data.instruments())
    assert len(setup.http.requests) == 1


def error_body(error_type: str) -> bytes:
    return json.dumps(
        {"status": "error", "message": "outside text", "error_type": error_type}
    ).encode()


def test_a_token_exception_means_the_session_was_rejected() -> None:
    setup = Setup(Response(403, error_body("TokenException")))
    with pytest.raises(SessionRejected) as rejected:
        run(setup.data.instruments())
    assert setup.sessions.checked == 1
    assert "outside" not in str(rejected.value)


def test_the_session_calls_do_not_call_back_into_the_session_manager() -> None:
    setup = Setup(Response(403, error_body("TokenException")))
    with pytest.raises(SessionRejected):
        setup.calls.profile("k", "t")
    assert setup.sessions.checked == 0


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (Response(429, error_body("NetworkException")), RateLimited),
        (Response(403, error_body("PermissionException")), TransportError),
        (Response(403, b"not json"), TransportError),
        (Response(500, b"outside text"), TransportError),
        (Response(400, b"outside text"), TransportError),
    ],
)
def test_other_failures(response: Response, expected: type[TransportError]) -> None:
    setup = Setup(response)
    with pytest.raises(expected) as failed:
        run(setup.data.instruments())
    assert type(failed.value) is expected
    assert "outside" not in str(failed.value)
    assert setup.sessions.checked == 0


# --- TLS and proxies --------------------------------------------------------------------


def test_every_connection_gets_a_verifying_tls_context() -> None:
    setup = Setup()
    run(setup.data.instruments())
    run(setup.data.open_stream())
    setup.calls.profile("k", "t")
    contexts = [context for _, _, context in setup.http.settings]
    contexts += [context for _, context in setup.streams.opened]
    assert len(contexts) == 3
    for context in contexts:
        assert context.verify_mode is ssl.CERT_REQUIRED
        assert context.check_hostname is True
    assert setup.http.debuglevels == [0, 0]


def test_the_real_http_connection_verifies_and_ignores_proxy_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    context = ssl.create_default_context()
    connection = transport.https_connection("api.kite.trade", 7.0, context)
    assert isinstance(connection, http.client.HTTPSConnection)
    assert (connection.host, connection.port, connection.timeout) == ("api.kite.trade", 443, 7.0)
    assert connection._context is context  # type: ignore[attr-defined]
    assert connection._tunnel_host is None  # type: ignore[attr-defined]


# --- The websockets library -------------------------------------------------------------


async def echo(connection: ServerConnection) -> None:
    async for message in connection:
        await connection.send(message)


def port_of(server: Any) -> int:
    return int(server.sockets[0].getsockname()[1])


class Trap:
    """A TCP server that counts connections and never answers."""

    def __init__(self) -> None:
        self.connections = 0
        self.writers: list[asyncio.StreamWriter] = []

    async def __aenter__(self) -> Trap:
        self.server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.port = port_of(self.server)
        return self

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self.writers.append(writer)

    async def __aexit__(self, *_: object) -> None:
        for writer in self.writers:
            writer.close()
        self.server.close()


class Redirector:
    def __init__(self, target: str) -> None:
        self.target = target

    async def __aenter__(self) -> Redirector:
        self.server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.port = port_of(self.server)
        return self

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            f"HTTP/1.1 302 Found\r\nLocation: {self.target}\r\nContent-Length: 0\r\n\r\n".encode()
        )
        await writer.drain()
        writer.close()

    async def __aexit__(self, *_: object) -> None:
        self.server.close()


def test_the_stream_does_not_follow_a_redirect() -> None:
    async def scenario() -> tuple[int, int]:
        async with Trap() as target, Redirector(f"ws://127.0.0.1:{target.port}/x") as first:
            url = f"ws://127.0.0.1:{first.port}?access_token={TOKEN}"
            with pytest.raises(Exception, match="302"):
                await transport.open_websocket(url, None)
            ours = target.connections
            # The control: the library on its own does follow it.
            with pytest.raises(TimeoutError):
                await library_connect(url, proxy=None, open_timeout=0.5)
            return ours, target.connections

    ours, library = run(scenario())
    assert ours == 0
    assert library == 1


def test_the_stream_ignores_proxy_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> int:
        async with Trap() as proxy, serve(echo, "127.0.0.1", 0) as server:
            for name in ("WS_PROXY", "ws_proxy", "WSS_PROXY", "wss_proxy", "HTTPS_PROXY"):
                monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.port}")
            monkeypatch.delenv("NO_PROXY", raising=False)
            monkeypatch.delenv("no_proxy", raising=False)
            # 'localhost' and '127.0.0.1' are never proxied by urllib, so ask the library
            # what it was told rather than relying on the address.
            monkeypatch.setattr("websockets.asyncio.client.get_proxy", _must_not_be_asked)
            socket = await transport.open_websocket(f"ws://127.0.0.1:{port_of(server)}", None)
            await socket.send("hello")
            assert await socket.recv() == "hello"
            await socket.close()
            return proxy.connections

    assert run(scenario()) == 0


def _must_not_be_asked(uri: object) -> str:
    raise AssertionError("the library looked for a proxy")


def test_the_stream_logs_nothing_even_at_debug(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    async def scenario() -> None:
        async with serve(echo, "127.0.0.1", 0, logger=quiet_server_logger()) as server:
            url = f"ws://127.0.0.1:{port_of(server)}/?api_key={KEY}&access_token={TOKEN}"
            socket = await transport.open_websocket(url, None)
            await socket.send("hello")
            await socket.recv()
            await socket.close()

    run(scenario())
    assert KEY not in caplog.text
    assert TOKEN not in caplog.text
    assert not [r for r in caplog.records if r.name.startswith(("websockets", "trading"))]


def quiet_server_logger() -> logging.Logger:
    logger = logging.Logger("test.server")
    logger.disabled = True
    return logger


def test_the_stream_caps_the_frame_size() -> None:
    async def big(connection: ServerConnection) -> None:
        await connection.send(b"x" * transport.MAX_FRAME_BYTES)
        await connection.send(b"x" * (transport.MAX_FRAME_BYTES + 1))
        await connection.wait_closed()

    async def scenario() -> None:
        async with serve(big, "127.0.0.1", 0) as server:
            socket = await transport.open_websocket(f"ws://127.0.0.1:{port_of(server)}", None)
            assert len(await socket.recv()) == transport.MAX_FRAME_BYTES
            with pytest.raises(Exception, match="1009"):
                await socket.recv()

    assert transport.MAX_FRAME_BYTES == 1024 * 1024
    run(scenario())


def test_the_stream_open_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    assert 0 < transport.STREAM_OPEN_TIMEOUT_S <= 10
    monkeypatch.setattr(transport, "STREAM_OPEN_TIMEOUT_S", 0.2)

    async def scenario() -> None:
        async with Trap() as silent:
            with pytest.raises(TimeoutError):
                await transport.open_websocket(f"ws://127.0.0.1:{silent.port}", None)

    run(scenario())


# --- The stream -------------------------------------------------------------------------


def test_the_stream_url_carries_the_key_and_token() -> None:
    setup = Setup()
    run(setup.data.open_stream())
    ((url, _),) = setup.streams.opened
    assert url == f"wss://ws.kite.trade?api_key={KEY}&access_token={TOKEN}"


def test_the_stream_sends_only_the_three_messages() -> None:
    setup = Setup()

    async def scenario() -> None:
        stream = await setup.data.open_stream()
        await stream.subscribe(["408065", "884737"])
        await stream.set_mode(StreamMode.FULL, ["408065"])
        await stream.unsubscribe(["884737"])
        for bad in (["abc"], ["1.5"], ["-1"], [""], ["\u0661"], []):
            with pytest.raises(RequestRefused):
                await stream.subscribe(bad)
        await stream.close()
        public = {name for name in dir(stream) if not name.startswith("_")}
        assert public == {"subscribe", "unsubscribe", "set_mode", "frames", "close"}

    run(scenario())
    assert [json.loads(message) for message in setup.streams.socket.sent] == [
        {"a": "subscribe", "v": [408065, 884737]},
        {"a": "mode", "v": ["full", [408065]]},
        {"a": "unsubscribe", "v": [884737]},
    ]
    assert setup.streams.socket.closed


def test_frames_end_on_a_normal_close_and_raise_our_error_otherwise() -> None:
    from websockets.exceptions import ConnectionClosedOK

    async def collect(socket: Socket) -> list[bytes | str]:
        setup = Setup(streams=Streams(socket))
        stream = await setup.data.open_stream()
        return [frame async for frame in stream.frames()]

    closed = ConnectionClosedOK(None, None)
    assert run(collect(Socket([b"\x00", "text", closed]))) == [b"\x00", "text"]
    with pytest.raises(TransportError) as failed:
        run(collect(Socket([OSError(TOKEN)])))
    assert TOKEN not in "".join(traceback.format_exception(failed.value))


def rejection(status: int) -> Exception:
    from websockets.datastructures import Headers
    from websockets.exceptions import InvalidStatus
    from websockets.http11 import Response as Handshake

    return InvalidStatus(Handshake(status, TOKEN, Headers()))


def test_a_rejected_stream_handshake() -> None:
    setup = Setup(streams=Streams(error=rejection(403)))
    with pytest.raises(SessionRejected):
        run(setup.data.open_stream())
    assert setup.sessions.checked == 1


def test_a_failed_stream_open_does_not_leak_the_url() -> None:
    error = OSError(f"wss://ws.kite.trade?api_key={KEY}&access_token={TOKEN}")
    setup = Setup(streams=Streams(error=error))
    with pytest.raises(TransportError) as failed:
        run(setup.data.open_stream())
    text = "".join(traceback.format_exception(failed.value))
    assert KEY not in text
    assert TOKEN not in text
    assert failed.value.__context__ is None


# --- Rate limits, on the injected clock -------------------------------------------------


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("bucket", "per_second"), [("quote", 1), ("historical", 3), ("other", 10)]
)
def test_a_limiter_waits_on_the_clock(bucket: str, per_second: int) -> None:
    async def scenario() -> None:
        clock = make_clock()
        limiter = getattr(RateLimits(clock), bucket)
        for _ in range(per_second):
            await limiter.acquire()
        waiting = asyncio.create_task(limiter.acquire())
        await settle()
        assert not waiting.done()
        clock.advance_to(NOW + timedelta(milliseconds=999))
        await settle()
        assert not waiting.done()
        clock.advance_to(NOW + timedelta(seconds=1))
        await settle()
        assert waiting.done()

    run(scenario())


def test_a_limiter_still_wakes_while_the_system_is_faulted() -> None:
    async def scenario() -> None:
        clock = SimClock(NOW, lambda *_: None, lambda: True, lambda: None)
        limiter = RateLimits(clock).quote
        await limiter.acquire()
        waiting = asyncio.create_task(limiter.acquire())
        await settle()
        clock.advance_to(NOW + timedelta(seconds=1))
        await settle()
        assert waiting.done()

    run(scenario())


def test_a_cancelled_wait_cancels_its_timer() -> None:
    async def scenario() -> None:
        clock = make_clock()
        limiter = RateLimits(clock).quote
        await limiter.acquire()
        waiting = asyncio.create_task(limiter.acquire())
        await settle()
        waiting.cancel()
        await settle()
        assert clock.next_due() is None

    run(scenario())


def test_the_synchronous_session_calls_are_refused_over_the_limit() -> None:
    setup = Setup()
    for _ in range(10):
        setup.calls.profile("k", "t")
    with pytest.raises(RateLimited):
        setup.calls.profile("k", "t")
    assert len(setup.http.requests) == 10
    setup.clock.advance_to(NOW + timedelta(seconds=1))
    setup.calls.profile("k", "t")


# --- Secrets ----------------------------------------------------------------------------


def test_repr_and_str_never_show_the_key_or_token() -> None:
    setup = Setup()

    async def scenario() -> list[object]:
        stream = await setup.data.open_stream()
        await setup.data.instruments()
        return [setup.data, setup.calls, stream, setup.limits]

    for item in run(scenario()):
        for text in (repr(item), str(item), repr(vars(item))):
            assert KEY not in text
            assert TOKEN not in text


def test_the_key_and_token_reach_no_log_event_or_exception(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    leak = OSError(f"Authorization: token {KEY}:{TOKEN}")
    failures: list[BaseException] = []
    for response in (
        leak,
        Response(302, location=f"https://x/?access_token={TOKEN}"),
        Response(403, error_body("TokenException")),
        Response(500, f"{KEY} {TOKEN}".encode()),
    ):
        setup = Setup(response)
        with pytest.raises(TransportError) as failed:
            run(setup.data.instruments())
        failures.append(failed.value)
        assert setup.bus.events == []
    # A token that http.client itself would quote in its error.
    bad = f"{TOKEN}\r\nX-Injected: 1"
    real = KiteMarketData(
        sessions=Sessions(bad),
        secrets=Secrets(),
        clock=make_clock(),
        bus=Bus(),
        limits=RateLimits(make_clock()),
        connect_http=_unconnected,
    )
    with pytest.raises(TransportError) as failed:
        run(real.instruments())
    failures.append(failed.value)
    printed = capsys.readouterr()
    text = caplog.text + printed.out + printed.err
    text += "".join("".join(traceback.format_exception(error)) for error in failures)
    assert KEY not in text
    assert TOKEN not in text


def _unconnected(host: str, timeout: float, context: ssl.SSLContext) -> Any:
    class NeverConnects(http.client.HTTPSConnection):
        def connect(self) -> None:
            raise AssertionError("the header is refused before anything is sent")

    return NeverConnects(host, timeout=timeout, context=context)
