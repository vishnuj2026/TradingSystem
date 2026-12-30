# P1-5: Session manager and the Zerodha session provider

Status: DONE, approved by the owner 30 December 2026 (decisions 50, 52 and 53). Needs: P1-6
(done). Open follow-ups: the login command (P1-10) and decision 32 (c).

Goal: the system holds a valid Zerodha session from the owner's daily login, and the token never
leaks.

## Blocked by

| Item | State |
|---|---|
| Review of the design below | Approved with additions (decision 53). |
| Read-only credentials | None found in the P1-6 notes (decision 46 stands). |
| Automating the daily login | **Blocked** (decisions 49 and 51). The owner logs in by hand. |
| Real login | Run by the owner (decision 37, docs/runbook-m1-login.md). Tests use a fake broker. |

Read first: CLAUDE.md, docs/design-spec.md section 5.18, docs/decisions.md (9, 12, 21, 28, 29, 46, 48,
52), docs/adapter-notes/zerodha.md.

Files to create or change:
- src/trading/core/interfaces.py (the additions below)
- src/trading/sessions/transport.py, manager.py, zerodha.py
- src/trading/storage/ (audit log)
- src/trading/app/profiles.py
- tests/test_sessions.py, tests/test_transport.py, tests/test_contracts.py,
  tests/test_architecture.py, tests/test_profiles.py
- pyproject.toml (one dependency, below)
- docs/design-spec.md (5.4, 5.18), docs/runbook-m1-login.md (the login steps, section 3)

## Network design (approved)

The `kiteconnect` library is not used in the market-data path: it contains every order method and
does its own networking (decision 52). `sessions/transport.py` is a thin transport of our own, and
the only module in that path that may use a network library (decision 48).

### Interface in core/interfaces.py

Feeds and instrument loaders may not import `sessions`, so they receive this from the composition
root. It has named data calls only: there is no method, URL, path, header or free message to pass,
so a caller cannot express an order. Responses come back as bytes; parsing is the caller's job.

```python
class TransportError(SafeMessageError):
    """A call failed. The message never holds a URL, a header or anything from the response."""

class RequestRefused(TransportError): ...   # not on the allow-list or over a limit; nothing sent
class SessionRejected(TransportError): ...  # the broker no longer accepts the session
class RateLimited(TransportError): ...

class QuoteKind(StrEnum):
    FULL = "full"
    OHLC = "ohlc"
    LTP = "ltp"

class CandleInterval(StrEnum):   # minute, 3minute, 5minute, 10minute, 15minute, 30minute,
    ...                          # 60minute, day

class StreamMode(StrEnum):
    LTP = "ltp"
    QUOTE = "quote"
    FULL = "full"

class MarketStream(ABC):
    async def subscribe(self, tokens: Sequence[str]) -> None: ...
    async def unsubscribe(self, tokens: Sequence[str]) -> None: ...
    async def set_mode(self, mode: StreamMode, tokens: Sequence[str]) -> None: ...
    def frames(self) -> AsyncIterator[bytes | str]: ...
    async def close(self) -> None: ...

class MarketDataTransport(ABC):
    broker: BrokerName

    async def instruments(self, exchange: str | None = None) -> bytes: ...
    async def quotes(self, kind: QuoteKind, keys: Sequence[str]) -> bytes: ...  # EXCHANGE:SYMBOL
    async def candles(
        self, token: str, interval: CandleInterval, start: datetime, end: datetime,
        *, continuous: bool = False, open_interest: bool = False,
    ) -> bytes: ...
    async def open_stream(self) -> MarketStream: ...
```

(All methods are abstract.) A quote call takes at most 500 keys for `full` and 1000 for `ohlc` and
`ltp`; a stream message at most 3000 numeric tokens.

The login calls are **not** in core. They are methods of a second class in transport.py, used only by
`sessions/zerodha.py`, so a feed cannot reach them: `exchange_token(api_key, request_token,
checksum)`, `logout(api_key, access_token)` and `profile(api_key, access_token)`. They are
synchronous, because `SessionManager.ensure_valid` is.

### Allow-list in sessions/transport.py

One constant table, deny by default. Every outbound request and connection passes one pure function,
`check_allowed(method, url)`, immediately before it is sent.

| Class | Method | Host | Whole path | Query keys |
|---|---|---|---|---|
| data | GET | api.kite.trade | `/instruments` | none |
| data | GET | api.kite.trade | `/instruments/(NSE\|BSE\|NFO\|BFO)` | none |
| data | GET | api.kite.trade | `/quote`, `/quote/ohlc`, `/quote/ltp` | `i` |
| data | GET | api.kite.trade | `/instruments/historical/{digits}/{interval}` | `from`, `to`, `continuous`, `oi` |
| data | WSS | ws.kite.trade | empty or `/` | `api_key`, `access_token` |
| session | POST | api.kite.trade | `/session/token` | none (form body) |
| session | DELETE | api.kite.trade | `/session/token` | `api_key`, `access_token` |
| session | GET | api.kite.trade | `/user/profile` | none |

`{interval}` is one of `minute`, `3minute`, `5minute`, `10minute`, `15minute`, `30minute`,
`60minute`, `day`.

- Scheme is exactly `https` or `wss`. No port, user name, fragment, percent-encoding or `..` in the
  path. The path must match whole, never by prefix.
- Redirects are never followed. Proxy settings from the environment are not used. TLS is verified.
- The stream sends only `subscribe`, `unsubscribe` and `mode`, built inside the module.
- A refusal raises `RequestRefused` and publishes `SystemAlert(CRITICAL)`: it means a code fault.
- **No URL, header or response body is logged or put in an exception.** The token travels in the
  WebSocket and logout URLs. Library errors are replaced by our own, raised outside the except
  block so the original is not chained.
- Response limits: instrument dump 32 MiB, full quote 4 MiB, ohlc and ltp 1 MiB, candles 8 MiB,
  session calls 64 KiB, a stream frame 1 MiB. Timeouts: dump 30 s, data 10 s, session 5 s,
  stream open 10 s. HTTP timeouts apply to each socket operation, not to the whole call.
- TLS uses `ssl.create_default_context()`.
- The rate limiter uses the injected clock. A data call waits; a session call that is over the
  limit raises `RateLimited`.
- The adapter notes' rate limits are kept here, the one place all calls pass.

### Who holds the token

The transport reads the session from `SessionManager` and the `DATA_` key from `SecretsProvider`,
and adds them itself. Feeds and loaders never see either. **This differs from spec 5.4** ("Adapter
... take the authenticated session from the broker session manager"), which would be reworded.

On a rejected session the transport calls `ensure_valid(broker)` and raises `SessionRejected`.
`ensure_valid` checks with `/user/profile`; for Zerodha a failure ends in OPERATOR_NEEDED.

### Network library

- HTTP: the standard library's `http.client`, which follows no redirects and reads no proxy
  settings. Data calls run in a worker thread.
- WebSocket: `websockets==17.4`, pinned. The standard library has no WebSocket client. Read from
  the installed version and tested against local servers:
  - Proxies: its default reads the environment; `proxy=None` turns that off.
  - Debug logging includes the request line, with the token: a private, disabled logger is passed.
  - Redirects: it follows them and **has no option to stop**. The transport overrides the method
    `process_redirect`. This is not a documented option: repeat the test before changing the pin.
  - Frame cap and open timeout: `max_size` and `open_timeout`.

## Requirements

- A base class and one provider, implementing `SessionManager`. May import core and storage only.
- Secrets are named by role: DATA_<broker>_..., TRADING_<broker>_.... A data-role request cannot
  read a TRADING_ name. Backtest builds load no credentials. Record and paper load `DATA_` only,
  and the profile guard refuses any `TRADING_` secret in them. Paper's orders go to the simulator.
- The token is held in memory; written to disk only if the flow requires it, encrypted.
- `session()` never returns an expired session. The documented expiry is 6 AM the next day.
- Renews before expiry and on an authentication error, then calls the renewal callbacks.
- Publishes `SessionStatusChanged` and `SystemAlert`. Never imports reporting.
- If login needs a human: OPERATOR_NEEDED and an alert.
- No automated login for Zerodha (decisions 46 and 49): no stored password or one-time code. When a
  new login is needed the session is OPERATOR_NEEDED. Automatic renewal is tested on the fake only.
- The `DATA_` key is handled as one that can place orders (decision 46).
- The market-data code path (feeds, hub, instruments, sessions) imports nothing that places orders,
  never imports `kiteconnect`, and calls no order method: `place_order`, `modify_order`,
  `cancel_order` or the others listed in the P1-6 notes.
- In that path only `sessions/transport.py` may import a network library (`socket`, `ssl`, `http`,
  `urllib.request`, `requests`, `httpx`, `aiohttp`, `websockets` and the like).
- Login retries are bounded, to avoid locking the account.
- The audit log records logins, renewals and failures, with no secrets.

## Acceptance tests (must pass; fake broker, fake clock, no network)

- Login, renewal before expiry and renewal after an authentication error.
- An expired session is never returned.
- The data role cannot obtain a trading secret.
- A fake secret and token appear in no log (the libraries' own loggers included), event, audit
  record, repr or exception.
- Repeated failure stops retrying and ends FAILED; a second factor gives OPERATOR_NEEDED.
- `check_allowed` accepts every row of the table and refuses every order path in the notes, a wrong
  method, host, scheme or query key, a longer path, `..` and percent-encoding.
- A redirect response is an error and nothing is sent to its target.
- The stream sends no message other than the three.
- Architecture test: an order import or call, `kiteconnect`, or a network library outside
  transport.py in the market-data path fails.
- Backtest refuses any credential set; record and paper refuse a trading one.

Done when: pytest, ruff and mypy are clean. **Human review:** credentials, login and the allow-list.
