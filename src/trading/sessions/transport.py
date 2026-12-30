"""The thin Kite Connect transport: the one module of the market-data path that uses the network.

Deny by default (decision 48): every request and connection passes check_allowed() immediately
before it is sent, and there is no way for a caller to give a method, URL, path, header or message.
The session calls are a separate class, for sessions/zerodha.py only.

No URL, header or response body is logged or put in an exception: the token travels in the
WebSocket and logout URLs. Library errors are replaced by our own, raised outside the except
block, so that the original is not chained. Redirects are not followed, proxy settings from the
environment are not used, and TLS is verified.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import json
import logging
import re
import ssl
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Protocol
from urllib.parse import urlencode

from websockets.asyncio.client import connect as websocket_connect
from websockets.exceptions import ConnectionClosedOK, InvalidStatus

from trading.core.clock import EXCHANGE_TZ
from trading.core.events import SystemAlert
from trading.core.interfaces import (
    CandleInterval,
    Clock,
    EventBus,
    MarketDataTransport,
    MarketStream,
    QuoteKind,
    RateLimited,
    RequestRefused,
    SecretsProvider,
    SessionManager,
    SessionRejected,
    StreamMode,
    TransportError,
)
from trading.core.types import BrokerName, Severity
from trading.sessions.manager import (
    CredentialRole,
    RoleSecrets,
    SessionError,
    secret_name,
)

API_HOST = "api.kite.trade"
STREAM_HOST = "ws.kite.trade"
BROKER = BrokerName("zerodha")
_VERSION = {"X-Kite-Version": "3"}
_USER_AGENT = "trading"

MIB = 1024 * 1024
MAX_FRAME_BYTES = MIB  # our own cap: the notes give no frame size
MAX_STREAM_TOKENS = 3000  # per connection
STREAM_OPEN_TIMEOUT_S = 10.0
STREAM_CLOSE_TIMEOUT_S = 5.0

_DUMP_CAP, _DUMP_TIMEOUT_S = 32 * MIB, 30.0
_CANDLE_CAP, _DATA_TIMEOUT_S = 8 * MIB, 10.0
_SESSION_CAP, _SESSION_TIMEOUT_S = 64 * 1024, 5.0  # these block the caller
_QUOTE_LIMITS = {  # kind: (path, keys per call, response cap)
    QuoteKind.FULL: ("/quote", 500, 4 * MIB),
    QuoteKind.OHLC: ("/quote/ohlc", 1000, MIB),
    QuoteKind.LTP: ("/quote/ltp", 1000, MIB),
}
_TOKEN = re.compile(r"[0-9]{1,18}")


# --- The allow-list ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Rule:
    method: str
    scheme: str
    host: str
    path: str  # a regular expression that the whole path must match
    query: frozenset[str] = frozenset()


_INTERVALS = "|".join(interval.value for interval in CandleInterval)

ALLOW_LIST: tuple[Rule, ...] = (
    # Data calls.
    Rule("GET", "https", API_HOST, r"/instruments"),
    Rule("GET", "https", API_HOST, r"/instruments/(NSE|BSE|NFO|BFO)"),
    Rule("GET", "https", API_HOST, r"/quote(/ohlc|/ltp)?", frozenset({"i"})),
    Rule(
        "GET",
        "https",
        API_HOST,
        rf"/instruments/historical/[0-9]+/({_INTERVALS})",
        frozenset({"from", "to", "continuous", "oi"}),
    ),
    Rule("GET", "wss", STREAM_HOST, r"/?", frozenset({"api_key", "access_token"})),
    # Session calls. These are not read-only.
    Rule("POST", "https", API_HOST, r"/session/token"),
    Rule("DELETE", "https", API_HOST, r"/session/token", frozenset({"api_key", "access_token"})),
    Rule("GET", "https", API_HOST, r"/user/profile"),
)

_URL = re.compile(r"(?P<scheme>[a-z]+)://(?P<host>[^/?]*)(?P<path>[^?]*)(\?(?P<query>.*))?")


def check_allowed(method: str, url: str) -> None:
    """Raise RequestRefused unless a rule matches method, scheme, host, path and query keys.

    The text is compared as it is: nothing is decoded or normalised first. A host with a port or
    a user name is a different host, so it matches no rule.
    """
    parts = _URL.fullmatch(url)
    if parts is not None and all("!" <= char <= "~" and char not in "#\\" for char in url):
        path = parts["path"]
        keys = {pair.split("=", 1)[0] for pair in (parts["query"] or "").split("&") if pair}
        if "%" not in path and ".." not in path:
            for rule in ALLOW_LIST:
                if (
                    (method, parts["scheme"], parts["host"])
                    == (rule.method, rule.scheme, rule.host)
                    and re.fullmatch(rule.path, path)
                    and keys <= rule.query
                ):
                    return
    raise RequestRefused("the request is not on the allow-list")


# --- Rate limits ------------------------------------------------------------------------


class RateLimiter:
    """At most `per_second` calls in any second, by the injected clock."""

    def __init__(self, clock: Clock, per_second: int) -> None:
        self._clock = clock
        self._sent: deque[datetime] = deque(maxlen=per_second)

    def _free_at(self) -> datetime | None:
        """None if a call may go now."""
        if len(self._sent) < (self._sent.maxlen or 0):
            return None
        due = self._sent[0] + timedelta(seconds=1)
        return due if self._clock.now() < due else None

    async def acquire(self) -> None:
        while (due := self._free_at()) is not None:
            woken: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            # Critical, so that a faulted system does not drop it and leave the call waiting.
            timer = self._clock.call_at(due, partial(_wake, woken), critical=True)
            try:
                await woken
            finally:
                timer.cancel()
        self._sent.append(self._clock.now())

    def take(self) -> None:
        """For synchronous calls: go now or raise RateLimited."""
        if self._free_at() is not None:
            raise RateLimited("too many calls in one second")
        self._sent.append(self._clock.now())


def _wake(waiter: asyncio.Future[None]) -> None:
    if not waiter.done():
        waiter.set_result(None)


class RateLimits:
    """The limits of the adapter notes. One instance is shared by both classes below."""

    def __init__(self, clock: Clock) -> None:
        self.quote = RateLimiter(clock, 1)
        self.historical = RateLimiter(clock, 3)
        self.other = RateLimiter(clock, 10)


# --- HTTP -------------------------------------------------------------------------------


class HttpResponse(Protocol):
    @property
    def status(self) -> int: ...

    def read(self, amount: int) -> bytes: ...


class HttpConnection(Protocol):
    def set_debuglevel(self, level: int) -> None: ...

    def request(
        self, method: str, url: str, body: bytes | None, headers: dict[str, str]
    ) -> None: ...

    def getresponse(self) -> HttpResponse: ...

    def close(self) -> None: ...


HttpFactory = Callable[[str, float, ssl.SSLContext], HttpConnection]


def https_connection(host: str, timeout: float, context: ssl.SSLContext) -> HttpConnection:
    """http.client follows no redirects and reads no proxy settings."""
    return http.client.HTTPSConnection(host, timeout=timeout, context=context)


class ResponseTooLarge(TransportError):
    """Over the size cap of the call. A safety limit: raise it only after seeing the real size."""


def _read(response: HttpResponse, cap: int) -> bytes | None:
    """None if the body is longer than the cap."""
    chunks: list[bytes] = []
    size = 0
    while size <= cap:
        chunk = response.read(min(65536, cap + 1 - size))
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        size += len(chunk)
    return None


def _send(
    connect: HttpFactory,
    method: str,
    path: str,
    *,
    headers: dict[str, str],
    timeout: float,
    cap: int,
    body: bytes | None = None,
) -> bytes:
    check_allowed(method, f"https://{API_HOST}{path}")
    context = ssl.create_default_context()
    connection: HttpConnection | None = None
    failure = ""
    status = 0
    payload: bytes | None = None
    try:
        connection = connect(API_HOST, timeout, context)
        connection.set_debuglevel(0)  # otherwise a global setting could print the headers
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        status = response.status
        payload = _read(response, cap)
    except TimeoutError:
        failure = "the call timed out"
    except Exception as error:
        failure = f"the call failed ({type(error).__name__})"
    finally:
        if connection is not None:
            connection.close()
    if failure:
        raise TransportError(failure)
    if 300 <= status < 400:
        raise TransportError("the broker answered with a redirect, which is not followed")
    if status == 429:
        raise RateLimited("the broker says there were too many calls")
    if status == 403 and _error_type(payload) == "TokenException":
        raise SessionRejected("the broker no longer accepts the session")
    if status != 200:
        side = "server" if status >= 500 else "client"
        raise TransportError(f"the broker answered with a {side} error")
    if payload is None:
        raise ResponseTooLarge("the response is too large")
    return payload


def _error_type(payload: bytes | None) -> object:
    try:
        return json.loads(payload or b"")["error_type"]
    except (ValueError, KeyError, TypeError):
        return None


def _alert(bus: EventBus, clock: Clock) -> None:
    """A refusal means a fault in our code."""
    bus.publish(
        SystemAlert(
            ts=clock.now(),
            severity=Severity.CRITICAL,
            message="the transport refused a request",
            module="sessions.transport",
        )
    )


# --- The stream -------------------------------------------------------------------------


class WebSocket(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> bytes | str: ...

    async def close(self) -> None: ...


StreamFactory = Callable[[str, ssl.SSLContext], Awaitable[WebSocket]]


class _NoRedirect(websocket_connect):
    """websockets 17.4 follows redirects and has no option to stop. This override does."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


def _silent_logger() -> logging.Logger:
    """websockets logs the request path, which holds the token, at DEBUG. This logs nothing."""
    logger = logging.Logger("trading.sessions.transport.websocket")  # not in the logger tree
    logger.disabled = True
    logger.propagate = False
    return logger


async def open_websocket(url: str, context: ssl.SSLContext | None) -> WebSocket:
    """`context` is None only in tests with a ws:// server; wss:// refuses None."""
    return await _NoRedirect(
        url,
        ssl=context,
        proxy=None,  # the default reads the environment
        logger=_silent_logger(),
        max_size=MAX_FRAME_BYTES,
        open_timeout=STREAM_OPEN_TIMEOUT_S,
        close_timeout=STREAM_CLOSE_TIMEOUT_S,
        compression=None,
        user_agent_header=_USER_AGENT,
    )


class _KiteStream(MarketStream):
    def __init__(self, socket: WebSocket, bus: EventBus, clock: Clock) -> None:
        self._socket = socket
        self._bus = bus
        self._clock = clock

    def __repr__(self) -> str:
        return "KiteStream()"

    async def subscribe(self, tokens: Sequence[str]) -> None:
        await self._send("subscribe", self._numbers(tokens))

    async def unsubscribe(self, tokens: Sequence[str]) -> None:
        await self._send("unsubscribe", self._numbers(tokens))

    async def set_mode(self, mode: StreamMode, tokens: Sequence[str]) -> None:
        await self._send("mode", [StreamMode(mode).value, self._numbers(tokens)])

    def _numbers(self, tokens: Sequence[str]) -> list[int]:
        if not 0 < len(tokens) <= MAX_STREAM_TOKENS or not all(map(_TOKEN.fullmatch, tokens)):
            _alert(self._bus, self._clock)
            raise RequestRefused("instrument tokens must be 1 to 3000 numbers")
        return [int(token) for token in tokens]

    async def _send(self, action: str, value: object) -> None:
        failure = ""
        try:
            await self._socket.send(json.dumps({"a": action, "v": value}))
        except Exception as error:
            failure = type(error).__name__
        if failure:
            raise TransportError(f"the stream failed ({failure})")

    async def frames(self) -> AsyncIterator[bytes | str]:
        while True:
            failure = ""
            try:
                frame = await self._socket.recv()
            except ConnectionClosedOK:
                return
            except Exception as error:
                failure = type(error).__name__
            if failure:
                raise TransportError(f"the stream failed ({failure})")
            yield frame

    async def close(self) -> None:
        failure = ""
        try:
            await self._socket.close()
        except Exception as error:
            failure = type(error).__name__
        if failure:
            raise TransportError(f"the stream did not close ({failure})")


# --- Data calls -------------------------------------------------------------------------


class KiteMarketData(MarketDataTransport):
    """Reads the session and the DATA_ key itself; callers never see either."""

    broker = BROKER

    def __init__(
        self,
        *,
        sessions: SessionManager,
        secrets: SecretsProvider,
        clock: Clock,
        bus: EventBus,
        limits: RateLimits,
        connect_http: HttpFactory = https_connection,
        connect_stream: StreamFactory = open_websocket,
    ) -> None:
        self._sessions = sessions
        self._secrets = RoleSecrets(secrets, CredentialRole.DATA)
        self._clock = clock
        self._bus = bus
        self._limits = limits
        self._connect_http = connect_http
        self._connect_stream = connect_stream

    def __repr__(self) -> str:
        return f"KiteMarketData(broker={self.broker!r})"

    async def instruments(self, exchange: str | None = None) -> bytes:
        path = "/instruments" if exchange is None else f"/instruments/{exchange}"
        return await self._get(path, self._limits.other, _DUMP_CAP, _DUMP_TIMEOUT_S)

    async def quotes(self, kind: QuoteKind, keys: Sequence[str]) -> bytes:
        path, most, cap = _QUOTE_LIMITS[QuoteKind(kind)]
        if not 0 < len(keys) <= most:
            _alert(self._bus, self._clock)
            raise RequestRefused(f"a {kind} quote call takes 1 to {most} instruments")
        query = urlencode([("i", key) for key in keys])
        return await self._get(f"{path}?{query}", self._limits.quote, cap, _DATA_TIMEOUT_S)

    async def candles(
        self,
        token: str,
        interval: CandleInterval,
        start: datetime,
        end: datetime,
        *,
        continuous: bool = False,
        open_interest: bool = False,
    ) -> bytes:
        query = [("from", _kite_time(start)), ("to", _kite_time(end))]
        if continuous:
            query.append(("continuous", "1"))
        if open_interest:
            query.append(("oi", "1"))
        path = f"/instruments/historical/{token}/{CandleInterval(interval).value}"
        return await self._get(
            f"{path}?{urlencode(query)}", self._limits.historical, _CANDLE_CAP, _DATA_TIMEOUT_S
        )

    async def open_stream(self) -> MarketStream:
        key, token = self._credentials()
        url = f"wss://{STREAM_HOST}?{urlencode({'api_key': key, 'access_token': token})}"
        try:
            check_allowed("GET", url)
        except RequestRefused:
            _alert(self._bus, self._clock)
            raise
        socket: WebSocket | None = None
        rejected = False
        failure = ""
        try:
            socket = await self._connect_stream(url, ssl.create_default_context())
        except InvalidStatus as error:
            rejected = error.response.status_code == 403
            failure = "InvalidStatus"
        except Exception as error:
            failure = type(error).__name__
        if rejected:
            self._session_rejected()
            raise SessionRejected("the broker no longer accepts the session")
        if socket is None:
            raise TransportError(f"the stream could not be opened ({failure})")
        return _KiteStream(socket, self._bus, self._clock)

    async def _get(self, path: str, limiter: RateLimiter, cap: int, timeout: float) -> bytes:
        await limiter.acquire()
        key, token = self._credentials()
        headers = {**_VERSION, "Authorization": f"token {key}:{token}"}
        try:
            return await asyncio.to_thread(
                _send,
                self._connect_http,
                "GET",
                path,
                headers=headers,
                timeout=timeout,
                cap=cap,
            )
        except RequestRefused:
            _alert(self._bus, self._clock)
            raise
        except SessionRejected:
            self._session_rejected()
            raise

    def _credentials(self) -> tuple[str, str]:
        key = self._secrets.get(secret_name(CredentialRole.DATA, self.broker, "API_KEY"))
        token = ""
        with contextlib.suppress(SessionError):
            token = self._sessions.session(self.broker).access_token
        if not token:
            raise SessionRejected("there is no valid session")
        return key, token

    def _session_rejected(self) -> None:
        # On failure the session manager has set the state and raised the alert.
        with contextlib.suppress(SessionError):
            self._sessions.ensure_valid(self.broker)


def _kite_time(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("datetimes must be timezone-aware")
    return moment.astimezone(EXCHANGE_TZ).strftime("%Y-%m-%d %H:%M:%S")


# --- Session calls ----------------------------------------------------------------------


class KiteSessionCalls:
    """For sessions/zerodha.py only. Synchronous, because SessionManager.ensure_valid is."""

    def __init__(
        self,
        *,
        clock: Clock,
        bus: EventBus,
        limits: RateLimits,
        connect_http: HttpFactory = https_connection,
    ) -> None:
        self._clock = clock
        self._bus = bus
        self._limits = limits
        self._connect_http = connect_http

    def __repr__(self) -> str:
        return "KiteSessionCalls()"

    def exchange_token(self, api_key: str, request_token: str, checksum: str) -> bytes:
        form = {"api_key": api_key, "request_token": request_token, "checksum": checksum}
        headers = {**_VERSION, "Content-Type": "application/x-www-form-urlencoded"}
        return self._call("POST", "/session/token", headers, urlencode(form).encode())

    def logout(self, api_key: str, access_token: str) -> None:
        query = urlencode({"api_key": api_key, "access_token": access_token})
        self._call("DELETE", f"/session/token?{query}", dict(_VERSION))

    def profile(self, api_key: str, access_token: str) -> bytes:
        headers = {**_VERSION, "Authorization": f"token {api_key}:{access_token}"}
        return self._call("GET", "/user/profile", headers)

    def _call(
        self, method: str, path: str, headers: dict[str, str], body: bytes | None = None
    ) -> bytes:
        self._limits.other.take()
        try:
            return _send(
                self._connect_http,
                method,
                path,
                headers=headers,
                timeout=_SESSION_TIMEOUT_S,
                cap=_SESSION_CAP,
                body=body,
            )
        except RequestRefused:
            _alert(self._bus, self._clock)
            raise
