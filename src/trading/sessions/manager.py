"""The broker session manager (spec 5.18): login, expiry, renewal, health and audit.

One LoginProvider per broker does the broker's own steps. This class holds the sessions, in
memory only. Secrets are read by role, with the role in the name (decision 28).

Nothing here logs or publishes the text of an error: only fixed text and type names.
"""

from __future__ import annotations

import contextlib
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from datetime import timedelta
from enum import StrEnum
from functools import partial

from trading.core.errors import SafeMessageError
from trading.core.events import SessionStatusChanged, SystemAlert
from trading.core.interfaces import (
    Clock,
    EventBus,
    SecretNotFound,
    SecretsProvider,
    SessionManager,
    SessionRejected,
    TimerHandle,
)
from trading.core.models import Session
from trading.core.types import BrokerName, SessionState, Severity
from trading.storage.audit import AuditEvent, AuditLog

RENEW_BEFORE = timedelta(minutes=15)
MAX_LOGIN_ATTEMPTS = 3  # few, so that a fault cannot lock the account

_STUCK = (SessionState.OPERATOR_NEEDED, SessionState.FAILED)  # only login() leaves these
_log = logging.getLogger(__name__)


class SessionError(SafeMessageError):
    """There is no usable session, or it could not be obtained."""

    def __init__(self, message: str, *, failure: str | None = None) -> None:
        super().__init__(message)
        self.failure = failure  # the type name of what caused it, never its text


class SessionUnavailable(SessionError):
    """No unexpired session is held."""


class OperatorNeeded(SessionError):
    """A person has to log in."""


class LoginFailed(SessionError):
    """Login failed as often as is allowed. Only login() tries again."""


class CredentialRole(StrEnum):
    DATA = "DATA"
    TRADING = "TRADING"


def secret_name(role: CredentialRole, broker: BrokerName, field: str) -> str:
    return f"{role.value}_{broker.upper()}_{field}"


class RoleSecrets(SecretsProvider):
    """A view of the secrets that can read one role's names and no others."""

    def __init__(self, source: SecretsProvider, role: CredentialRole) -> None:
        self._source = source
        self._role = role

    def __repr__(self) -> str:
        return f"RoleSecrets({self._role.value})"

    def get(self, name: str) -> str:
        if not name.startswith(f"{self._role.value}_"):
            raise SecretNotFound(f"secret {name!r} is not available to the {self._role} role")
        return self._source.get(name)


class LoginProvider(ABC):
    """One broker's login flow. The calls are synchronous, as ensure_valid is."""

    broker: BrokerName

    @abstractmethod
    def login(self) -> Session:
        """A new session. Raise OperatorNeeded if a person has to act first."""

    @abstractmethod
    def check(self, session: Session) -> None:
        """Raise SessionRejected if the broker no longer accepts the session."""

    @abstractmethod
    def logout(self, session: Session) -> None:
        """End the session at the broker."""


class BrokerSessions(SessionManager):
    def __init__(
        self,
        providers: Sequence[LoginProvider],
        *,
        clock: Clock,
        bus: EventBus,
        audit: AuditLog,
        renew_before: timedelta = RENEW_BEFORE,
        max_attempts: int = MAX_LOGIN_ATTEMPTS,
    ) -> None:
        self._providers = {provider.broker: provider for provider in providers}
        self._clock = clock
        self._bus = bus
        self._audit = audit
        self._renew_before = renew_before
        self._max_attempts = max_attempts
        self._sessions: dict[BrokerName, Session] = {}
        self._states = dict.fromkeys(self._providers, SessionState.EXPIRED)
        self._timers: dict[BrokerName, list[TimerHandle]] = {}
        self._logged_in: set[BrokerName] = set()  # a later login is a renewal
        self._callbacks: list[Callable[[BrokerName], None]] = []

    def __repr__(self) -> str:
        return f"BrokerSessions(brokers={sorted(self._providers)})"

    # --- SessionManager -------------------------------------------------------------

    def session(self, broker: BrokerName) -> Session:
        self._provider(broker)
        session = self._current(broker)
        if session is None:
            raise SessionUnavailable(f"there is no valid session for {broker}")
        return session

    def ensure_valid(self, broker: BrokerName) -> None:
        provider = self._provider(broker)
        session = self._current(broker)
        if session is not None:
            rejected = False
            failure = ""
            try:
                provider.check(session)
            except SessionRejected:
                rejected = True
            except Exception as error:
                failure = type(error).__name__
            if failure:  # it may still be good: keep it
                raise SessionError(
                    f"could not check the session of {broker} ({failure})", failure=failure
                )
            if not rejected:
                near = session.expires_at - self._clock.now() <= self._renew_before
                if near and self._states[broker] not in _STUCK:
                    self._try_renew(broker)
                return
            self._drop(broker)
            self._record(broker, AuditEvent.REJECTED)
            if self._states[broker] not in _STUCK:
                self._set_state(broker, SessionState.EXPIRED)
        if self._states[broker] is SessionState.OPERATOR_NEEDED:
            raise OperatorNeeded(f"{broker} needs a person to log in")
        if self._states[broker] is SessionState.FAILED:
            raise LoginFailed(f"login to {broker} has failed")
        self._renew(broker)

    def health(self, broker: BrokerName) -> SessionState:
        self._provider(broker)
        self._current(broker)
        return self._states[broker]

    def on_session_renewed(self, callback: Callable[[BrokerName], None]) -> None:
        self._callbacks.append(callback)

    # --- Operator actions -----------------------------------------------------------

    def login(self, broker: BrokerName) -> None:
        """Log in now, also after OPERATOR_NEEDED or FAILED."""
        self._provider(broker)
        self._renew(broker)

    def logout(self, broker: BrokerName) -> None:
        """End the session. It is dropped here even if the broker call fails."""
        provider = self._provider(broker)
        session = self._current(broker)
        if session is None:
            return
        failure = ""
        try:
            provider.logout(session)
        except Exception as error:
            failure = type(error).__name__
        self._drop(broker)
        self._record(broker, AuditEvent.LOGOUT)
        self._set_state(broker, SessionState.EXPIRED)
        if failure:
            raise SessionError(f"logout from {broker} failed ({failure})", failure=failure)

    # --- Internals ------------------------------------------------------------------

    def _provider(self, broker: BrokerName) -> LoginProvider:
        provider = self._providers.get(broker)
        if provider is None:
            raise SessionError(f"no login provider for {broker}")
        return provider

    def _current(self, broker: BrokerName) -> Session | None:
        """The held session, after dropping it if it has expired. Does not rely on a timer."""
        session = self._sessions.get(broker)
        if session is not None and self._clock.now() >= session.expires_at:
            self._drop(broker)
            self._record(broker, AuditEvent.EXPIRED)
            if self._states[broker] not in _STUCK:
                self._set_state(broker, SessionState.EXPIRED)
            return None
        return session

    def _drop(self, broker: BrokerName) -> None:
        self._sessions.pop(broker, None)
        for timer in self._timers.pop(broker, []):
            timer.cancel()

    def _try_renew(self, broker: BrokerName) -> None:
        with contextlib.suppress(SessionError):  # _renew has set the state and raised the alert
            self._renew(broker)

    def _renew(self, broker: BrokerName) -> None:
        provider = self._providers[broker]
        cause: str | None = None
        for _ in range(self._max_attempts):
            session: Session | None = None
            needs_operator = False
            failure = "expired session"
            try:
                session = provider.login()
            except OperatorNeeded:
                needs_operator = True
            except Exception as error:
                failure = cause = type(error).__name__
            if needs_operator:
                self._record(broker, AuditEvent.OPERATOR_NEEDED)
                self._set_state(broker, SessionState.OPERATOR_NEEDED)
                self._alert(f"{broker}: a person has to log in")
                raise OperatorNeeded(f"{broker} needs a person to log in")
            if session is not None and session.expires_at > self._clock.now():
                self._adopt(broker, session)
                return
            self._record(broker, AuditEvent.LOGIN_FAILED)
            _log.error("login to %s failed (%s)", broker, failure)
        self._set_state(broker, SessionState.FAILED)
        self._alert(f"{broker}: login failed {self._max_attempts} times")
        raise LoginFailed(f"login to {broker} has failed", failure=cause)

    def _adopt(self, broker: BrokerName, session: Session) -> None:
        renewal = broker in self._logged_in
        self._drop(broker)
        self._sessions[broker] = session
        self._logged_in.add(broker)
        self._record(broker, AuditEvent.RENEWED if renewal else AuditEvent.LOGIN)
        self._set_state(broker, SessionState.VALID)
        timers = [
            self._clock.call_at(session.expires_at, partial(self._on_expiry, broker)),
        ]
        renew_at = session.expires_at - self._renew_before
        if renew_at > self._clock.now():  # else a short session would renew without end
            timers.append(self._clock.call_at(renew_at, partial(self._on_expiring, broker)))
        self._timers[broker] = timers
        if renewal:
            for callback in self._callbacks:
                try:
                    callback(broker)
                except Exception as error:
                    _log.error(
                        "a renewal callback for %s failed (%s)", broker, type(error).__name__
                    )

    def _on_expiring(self, broker: BrokerName) -> None:
        if self._current(broker) is None or self._states[broker] in _STUCK:
            return
        self._set_state(broker, SessionState.EXPIRING)
        self._try_renew(broker)

    def _on_expiry(self, broker: BrokerName) -> None:
        self._current(broker)

    def _set_state(self, broker: BrokerName, state: SessionState) -> None:
        if self._states[broker] is state:
            return
        self._states[broker] = state
        session = self._sessions.get(broker)
        self._bus.publish(
            SessionStatusChanged(
                ts=self._clock.now(),
                broker=broker,
                state=state,
                expires_at=session.expires_at if session else None,
            )
        )

    def _alert(self, message: str) -> None:
        self._bus.publish(
            SystemAlert(
                ts=self._clock.now(),
                severity=Severity.CRITICAL,
                message=message,
                module="sessions.manager",
            )
        )

    def _record(self, broker: BrokerName, event: AuditEvent) -> None:
        try:
            self._audit.record(self._clock.now(), broker, event)
        except OSError as error:
            _log.error("the audit log could not be written (%s)", type(error).__name__)
