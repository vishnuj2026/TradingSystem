"""The session manager, the Zerodha provider and the audit log (card P1-5). Fakes only."""

from __future__ import annotations

import hashlib
import json
import logging
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading.core.clock import EXCHANGE_TZ, SimClock
from trading.core.events import Event, SessionStatusChanged, SystemAlert
from trading.core.interfaces import (
    EventBus,
    SecretNotFound,
    SecretsProvider,
    SessionRejected,
    TransportError,
)
from trading.core.models import Session
from trading.core.types import BrokerName, SessionState
from trading.sessions.manager import (
    BrokerSessions,
    CredentialRole,
    LoginFailed,
    LoginProvider,
    OperatorNeeded,
    RoleSecrets,
    SessionError,
    SessionUnavailable,
    secret_name,
)
from trading.sessions.zerodha import ZerodhaLogin
from trading.storage.audit import AuditLog

NOW = datetime(2031, 3, 3, 8, 0, tzinfo=EXCHANGE_TZ)
EXPIRY = datetime(2031, 3, 4, 6, 0, tzinfo=EXCHANGE_TZ)
KEY = "fakekey-000111"
SECRET = "fakesecret-444555"
TOKEN = "faketoken-222333"
REQUEST = "fakerequest-666777"
FAKE = BrokerName("fake")
ZERODHA = BrokerName("zerodha")


class Bus(EventBus):
    def __init__(self) -> None:
        self.events: list[Event] = []

    def publish(self, event: Event) -> None:
        self.events.append(event)

    def subscribe(self, event_type: Any, handler: Any, *, critical: bool = False) -> None:
        raise NotImplementedError

    @property
    def states(self) -> list[SessionState]:
        return [e.state for e in self.events if isinstance(e, SessionStatusChanged)]

    @property
    def alerts(self) -> list[SystemAlert]:
        return [e for e in self.events if isinstance(e, SystemAlert)]


class FakeProvider(LoginProvider):
    broker = FAKE

    def __init__(self, clock: SimClock) -> None:
        self.clock = clock
        self.logins = 0
        self.checks = 0
        self.logouts = 0
        self.login_errors: list[Exception] = []
        self.check_errors: list[Exception] = []
        self.lifetime = timedelta(hours=22)

    def login(self) -> Session:
        self.logins += 1
        if self.login_errors:
            raise self.login_errors.pop(0)
        return Session(FAKE, self.clock.now() + self.lifetime, f"{TOKEN}-{self.logins}")

    def check(self, session: Session) -> None:
        self.checks += 1
        if self.check_errors:
            raise self.check_errors.pop(0)

    def logout(self, session: Session) -> None:
        self.logouts += 1


class Setup:
    def __init__(self, tmp_path: Path) -> None:
        self.clock = SimClock(NOW, lambda *_: None, lambda: False, lambda: None)
        self.bus = Bus()
        self.provider = FakeProvider(self.clock)
        self.path = tmp_path / "audit.jsonl"
        self.manager = BrokerSessions(
            [self.provider], clock=self.clock, bus=self.bus, audit=AuditLog(self.path)
        )
        self.renewed: list[BrokerName] = []
        self.manager.on_session_renewed(self.renewed.append)

    def audit(self) -> list[str]:
        return [json.loads(line)["event"] for line in self.path.read_text().splitlines()]


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


# --- Login and renewal ------------------------------------------------------------------


def test_login(setup: Setup) -> None:
    assert setup.manager.health(FAKE) is SessionState.EXPIRED
    with pytest.raises(SessionUnavailable):
        setup.manager.session(FAKE)
    setup.manager.ensure_valid(FAKE)
    assert setup.manager.session(FAKE).access_token == f"{TOKEN}-1"
    assert setup.manager.health(FAKE) is SessionState.VALID
    assert setup.bus.states == [SessionState.VALID]
    assert setup.audit() == ["login"]
    assert setup.renewed == []


def test_a_valid_session_is_checked_not_renewed(setup: Setup) -> None:
    setup.manager.ensure_valid(FAKE)
    setup.manager.ensure_valid(FAKE)
    assert (setup.provider.logins, setup.provider.checks) == (1, 1)


def test_renewal_before_expiry(setup: Setup) -> None:
    setup.manager.ensure_valid(FAKE)
    expires = setup.manager.session(FAKE).expires_at
    setup.clock.advance_to(expires - timedelta(minutes=15, seconds=1))
    assert setup.provider.logins == 1
    setup.clock.advance_to(expires - timedelta(minutes=15))
    assert setup.provider.logins == 2
    assert setup.manager.session(FAKE).access_token == f"{TOKEN}-2"
    assert setup.renewed == [FAKE]
    assert setup.bus.states == [SessionState.VALID, SessionState.EXPIRING, SessionState.VALID]
    assert setup.audit() == ["login", "renewed"]


def test_renewal_after_an_authentication_error(setup: Setup) -> None:
    setup.manager.ensure_valid(FAKE)
    setup.provider.check_errors.append(SessionRejected("rejected"))
    setup.manager.ensure_valid(FAKE)
    assert setup.manager.session(FAKE).access_token == f"{TOKEN}-2"
    assert setup.renewed == [FAKE]
    assert setup.audit() == ["login", "rejected", "renewed"]


def test_a_check_that_could_not_be_made_keeps_the_session(setup: Setup) -> None:
    setup.manager.ensure_valid(FAKE)
    setup.provider.check_errors.append(TransportError("the connection failed"))
    with pytest.raises(SessionError):
        setup.manager.ensure_valid(FAKE)
    assert setup.manager.session(FAKE).access_token == f"{TOKEN}-1"
    assert setup.provider.logins == 1


def test_a_failing_renewal_callback_does_not_stop_the_others(setup: Setup) -> None:
    def broken(broker: BrokerName) -> None:
        raise RuntimeError("callback")

    setup.manager.on_session_renewed(broken)
    later: list[BrokerName] = []
    setup.manager.on_session_renewed(later.append)
    setup.manager.ensure_valid(FAKE)
    setup.provider.check_errors.append(SessionRejected("rejected"))
    setup.manager.ensure_valid(FAKE)
    assert later == [FAKE]


# --- Expiry -----------------------------------------------------------------------------


def test_an_expired_session_is_never_returned(setup: Setup) -> None:
    setup.manager.ensure_valid(FAKE)
    expires = setup.manager.session(FAKE).expires_at
    setup.provider.login_errors = [OperatorNeeded("by hand")]
    setup.clock.advance_to(expires - timedelta(seconds=1))
    assert setup.manager.health(FAKE) is SessionState.OPERATOR_NEEDED
    assert setup.manager.session(FAKE).expires_at == expires  # still good until it ends
    setup.manager.ensure_valid(FAKE)
    setup.clock.advance_to(expires)
    with pytest.raises(SessionUnavailable):
        setup.manager.session(FAKE)
    with pytest.raises(OperatorNeeded):
        setup.manager.ensure_valid(FAKE)
    assert setup.provider.logins == 2


def test_expiry_is_checked_even_if_no_timer_ran(tmp_path: Path) -> None:
    faulted = [False]
    setup = Setup(tmp_path)
    clock = SimClock(NOW, lambda *_: None, lambda: faulted[0], lambda: None)
    provider = FakeProvider(clock)
    manager = BrokerSessions(
        [provider], clock=clock, bus=setup.bus, audit=AuditLog(tmp_path / "a.jsonl")
    )
    manager.ensure_valid(FAKE)
    faulted[0] = True  # non-critical timers are dropped
    clock.advance_to(NOW + timedelta(hours=23))
    with pytest.raises(SessionUnavailable):
        manager.session(FAKE)
    assert manager.health(FAKE) is SessionState.EXPIRED


def test_a_login_that_returns_an_expired_session_fails(setup: Setup) -> None:
    setup.provider.lifetime = timedelta(0)
    with pytest.raises(LoginFailed):
        setup.manager.ensure_valid(FAKE)
    with pytest.raises(SessionUnavailable):
        setup.manager.session(FAKE)


# --- Failure ----------------------------------------------------------------------------


def test_repeated_failure_stops_retrying_and_ends_failed(setup: Setup) -> None:
    setup.provider.login_errors = [TransportError("down") for _ in range(10)]
    with pytest.raises(LoginFailed):
        setup.manager.ensure_valid(FAKE)
    assert setup.provider.logins == 3
    assert setup.manager.health(FAKE) is SessionState.FAILED
    for _ in range(5):
        with pytest.raises(LoginFailed):
            setup.manager.ensure_valid(FAKE)
    assert setup.provider.logins == 3
    assert len(setup.bus.alerts) == 1
    assert setup.audit() == ["login_failed"] * 3


def test_the_operator_can_try_again_after_a_failure(setup: Setup) -> None:
    setup.provider.login_errors = [TransportError("down") for _ in range(3)]
    with pytest.raises(LoginFailed):
        setup.manager.ensure_valid(FAKE)
    setup.manager.login(FAKE)
    assert setup.manager.health(FAKE) is SessionState.VALID


def test_a_second_factor_gives_operator_needed(setup: Setup) -> None:
    setup.provider.login_errors = [OperatorNeeded("one-time code")]
    with pytest.raises(OperatorNeeded):
        setup.manager.ensure_valid(FAKE)
    assert setup.provider.logins == 1
    assert setup.manager.health(FAKE) is SessionState.OPERATOR_NEEDED
    assert setup.bus.states == [SessionState.OPERATOR_NEEDED]
    assert len(setup.bus.alerts) == 1
    with pytest.raises(OperatorNeeded):
        setup.manager.ensure_valid(FAKE)
    assert setup.provider.logins == 1


def test_logout(setup: Setup) -> None:
    setup.manager.ensure_valid(FAKE)
    setup.manager.logout(FAKE)
    assert setup.provider.logouts == 1
    assert setup.manager.health(FAKE) is SessionState.EXPIRED
    with pytest.raises(SessionUnavailable):
        setup.manager.session(FAKE)
    setup.clock.advance_to(NOW + timedelta(days=2))
    assert setup.provider.logins == 1  # no renewal timer is left


def test_an_unknown_broker(setup: Setup) -> None:
    with pytest.raises(SessionError):
        setup.manager.ensure_valid(BrokerName("other"))


# --- Secrets by role --------------------------------------------------------------------


class Secrets(SecretsProvider):
    def __init__(self, **values: str) -> None:
        self.values = values

    def get(self, name: str) -> str:
        if name not in self.values:
            raise SecretNotFound(f"secret {name!r} is not set")
        return self.values[name]


def test_secret_names_carry_the_role_and_broker() -> None:
    assert secret_name(CredentialRole.DATA, ZERODHA, "API_KEY") == "DATA_ZERODHA_API_KEY"
    assert secret_name(CredentialRole.TRADING, ZERODHA, "API_KEY") == "TRADING_ZERODHA_API_KEY"


@pytest.mark.parametrize(
    "name", ["TRADING_ZERODHA_API_KEY", "trading_zerodha_api_key", "ZERODHA_API_KEY", "DATAX"]
)
def test_the_data_role_cannot_obtain_a_trading_secret(name: str) -> None:
    source = Secrets(**{name: "fake-trading-value"})
    data = RoleSecrets(source, CredentialRole.DATA)
    with pytest.raises(SecretNotFound) as refused:
        data.get(name)
    assert "fake-trading-value" not in str(refused.value)


# --- Zerodha ----------------------------------------------------------------------------


class Calls:
    def __init__(self, response: bytes | None = None) -> None:
        self.response = response or json.dumps(
            {
                "status": "success",
                "data": {
                    "access_token": TOKEN,
                    "public_token": "fake-public",
                    "user_name": "Fake Person",
                },
            }
        ).encode()
        self.exchanged: list[tuple[str, str, str]] = []
        self.profiles: list[tuple[str, str]] = []
        self.logouts: list[tuple[str, str]] = []

    def exchange_token(self, api_key: str, request_token: str, checksum: str) -> bytes:
        self.exchanged.append((api_key, request_token, checksum))
        return self.response

    def profile(self, api_key: str, access_token: str) -> bytes:
        self.profiles.append((api_key, access_token))
        return b"{}"

    def logout(self, api_key: str, access_token: str) -> None:
        self.logouts.append((api_key, access_token))


def zerodha(
    tmp_path: Path, calls: Calls, now: datetime = NOW
) -> tuple[ZerodhaLogin, BrokerSessions, Bus, SimClock]:
    clock = SimClock(now, lambda *_: None, lambda: False, lambda: None)
    secrets = Secrets(DATA_ZERODHA_API_KEY=KEY, DATA_ZERODHA_API_SECRET=SECRET)
    provider = ZerodhaLogin(
        calls=calls, secrets=secrets, role=CredentialRole.DATA, clock=clock
    )
    bus = Bus()
    manager = BrokerSessions(
        [provider], clock=clock, bus=bus, audit=AuditLog(tmp_path / "audit.jsonl")
    )
    return provider, manager, bus, clock


def test_zerodha_needs_the_owner_to_log_in(tmp_path: Path) -> None:
    calls = Calls()
    _, manager, _, _ = zerodha(tmp_path, calls)
    with pytest.raises(OperatorNeeded):
        manager.ensure_valid(ZERODHA)
    assert calls.exchanged == []


def test_zerodha_exchanges_the_request_token_once(tmp_path: Path) -> None:
    calls = Calls()
    provider, manager, _, _ = zerodha(tmp_path, calls)
    provider.offer_request_token(REQUEST)
    manager.login(ZERODHA)
    checksum = hashlib.sha256((KEY + REQUEST + SECRET).encode()).hexdigest()
    assert calls.exchanged == [(KEY, REQUEST, checksum)]
    session = manager.session(ZERODHA)
    assert (session.access_token, session.expires_at, dict(session.headers)) == (TOKEN, EXPIRY, {})
    manager.ensure_valid(ZERODHA)
    assert calls.profiles == [(KEY, TOKEN)]
    manager.logout(ZERODHA)
    assert calls.logouts == [(KEY, TOKEN)]
    with pytest.raises(OperatorNeeded):
        manager.login(ZERODHA)  # the request token was used up


@pytest.mark.parametrize(
    ("hour", "day"),
    [(5, 3), (6, 4), (23, 4)],  # before 6 AM the session ends the same morning
)
def test_zerodha_expiry_is_the_next_6_am(tmp_path: Path, hour: int, day: int) -> None:
    provider, manager, _, _ = zerodha(tmp_path, Calls(), NOW.replace(hour=hour))
    provider.offer_request_token(REQUEST)
    manager.login(ZERODHA)
    assert manager.session(ZERODHA).expires_at == EXPIRY.replace(day=day)


@pytest.mark.parametrize(
    "response",
    [
        b"not json",
        b"[]",
        b'{"data": null}',
        b'{"data": {}}',
        b'{"data": {"access_token": ""}}',
        b'{"data": {"access_token": 5}}',
    ],
)
def test_zerodha_refuses_a_response_it_does_not_understand(
    tmp_path: Path, response: bytes
) -> None:
    provider, manager, _, _ = zerodha(tmp_path, Calls(response))
    provider.offer_request_token(REQUEST)
    with pytest.raises(SessionError):
        manager.login(ZERODHA)
    with pytest.raises(SessionUnavailable):
        manager.session(ZERODHA)


# --- Secrets appear nowhere -------------------------------------------------------------


def test_no_secret_appears_in_any_log_event_audit_record_repr_or_exception(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    everything = f"{KEY} {SECRET} {TOKEN} {REQUEST}"

    class Leaky(Calls):
        def profile(self, api_key: str, access_token: str) -> bytes:
            raise RuntimeError(everything)

        def logout(self, api_key: str, access_token: str) -> None:
            raise RuntimeError(everything)

        def exchange_token(self, api_key: str, request_token: str, checksum: str) -> bytes:
            if self.exchanged:
                raise RuntimeError(everything)
            return super().exchange_token(api_key, request_token, checksum)

    failures: list[BaseException] = []
    provider, manager, bus, _ = zerodha(tmp_path, Leaky())

    def callback(broker: BrokerName) -> None:
        raise RuntimeError(everything)

    manager.on_session_renewed(callback)
    seen: list[object] = [provider, manager]
    provider.offer_request_token(REQUEST)
    seen.append(repr(vars(provider)))
    manager.login(ZERODHA)
    seen.append(manager.session(ZERODHA))
    for action in (manager.ensure_valid, manager.logout):
        try:
            action(ZERODHA)
        except SessionError as error:
            failures.append(error)
    provider.offer_request_token(REQUEST)
    with pytest.raises(SessionError) as failed:
        manager.login(ZERODHA)
    failures.append(failed.value)

    text = caplog.text + (tmp_path / "audit.jsonl").read_text()
    text += repr(bus.events) + "".join(repr(item) + str(item) for item in seen)
    text += "".join("".join(traceback.format_exception(error)) for error in failures)
    for secret in (KEY, SECRET, TOKEN, REQUEST):
        assert secret not in text


# --- The audit log ----------------------------------------------------------------------


def test_the_audit_log_is_appended_with_utc_times(setup: Setup) -> None:
    setup.manager.ensure_valid(FAKE)
    setup.manager.logout(FAKE)
    lines = [json.loads(line) for line in setup.path.read_text().splitlines()]
    assert lines == [
        {"ts": "2031-03-03T02:30:00+00:00", "broker": "fake", "event": "login"},
        {"ts": "2031-03-03T02:30:00+00:00", "broker": "fake", "event": "logout"},
    ]


def test_an_audit_log_that_cannot_be_written_does_not_stop_a_login(tmp_path: Path) -> None:
    clock = SimClock(NOW, lambda *_: None, lambda: False, lambda: None)
    manager = BrokerSessions(
        [FakeProvider(clock)], clock=clock, bus=Bus(), audit=AuditLog(tmp_path)  # a folder
    )
    manager.ensure_valid(FAKE)
    assert manager.health(FAKE) is SessionState.VALID


def test_a_failure_names_the_type_that_caused_it(setup: Setup) -> None:
    setup.provider.login_errors = [RuntimeError(f"boom {TOKEN}")] * 3
    with pytest.raises(LoginFailed) as failed:
        setup.manager.login(FAKE)
    assert failed.value.failure == "RuntimeError"
    assert TOKEN not in str(failed.value)
    setup.provider.login_errors = []
    setup.manager.login(FAKE)
    setup.provider.check_errors = [TransportError("no answer")]
    with pytest.raises(SessionError) as unchecked:
        setup.manager.ensure_valid(FAKE)
    assert unchecked.value.failure == "TransportError"
