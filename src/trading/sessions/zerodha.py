"""Zerodha's login (docs/adapter-notes/zerodha.md). The owner logs in by hand (decision 49).

The owner opens Zerodha's login page in a browser, and the redirect carries a request token that
is good for a few minutes. It is offered here once and exchanged for the access token. No password
or one-time code is ever held.

Session.headers stays empty: the transport builds its own headers.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from datetime import datetime, time, timedelta
from typing import Protocol

from trading.core.clock import EXCHANGE_TZ
from trading.core.interfaces import Clock, SecretsProvider
from trading.core.models import Session
from trading.core.types import BrokerName
from trading.sessions.manager import (
    CredentialRole,
    LoginProvider,
    OperatorNeeded,
    RoleSecrets,
    SessionError,
    secret_name,
)

BROKER = BrokerName("zerodha")
_EXPIRY_TIME = time(6, 0)  # "6 AM the next day"; the earlier 6 AM is taken to be safe


class SessionCalls(Protocol):
    """The three session calls of the transport."""

    def exchange_token(self, api_key: str, request_token: str, checksum: str) -> bytes: ...

    def profile(self, api_key: str, access_token: str) -> bytes: ...

    def logout(self, api_key: str, access_token: str) -> None: ...


class _Hidden:
    """Keeps a value out of repr."""

    def __init__(self, value: str) -> None:
        self.value = value

    def __repr__(self) -> str:
        return "***"


class ZerodhaLogin(LoginProvider):
    broker = BROKER

    def __init__(
        self,
        *,
        calls: SessionCalls,
        secrets: SecretsProvider,
        role: CredentialRole,
        clock: Clock,
    ) -> None:
        self._calls = calls
        self._role = role
        self._secrets = RoleSecrets(secrets, role)
        self._clock = clock
        self._pending: _Hidden | None = None

    def __repr__(self) -> str:
        return f"ZerodhaLogin(role={self._role.value})"

    def offer_request_token(self, request_token: str) -> None:
        """The token from the redirect of the owner's login. The next login() uses it up."""
        self._pending = _Hidden(request_token.strip()) if request_token.strip() else None

    def login(self) -> Session:
        pending, self._pending = self._pending, None
        if pending is None:
            raise OperatorNeeded("Zerodha needs the owner to log in by hand")
        api_key = self._secret("API_KEY")
        checksum = hashlib.sha256(
            (api_key + pending.value + self._secret("API_SECRET")).encode()
        ).hexdigest()
        body = self._calls.exchange_token(api_key, pending.value, checksum)
        return Session(BROKER, self._next_expiry(), _access_token(body))

    def check(self, session: Session) -> None:
        self._calls.profile(self._secret("API_KEY"), session.access_token)

    def logout(self, session: Session) -> None:
        self._calls.logout(self._secret("API_KEY"), session.access_token)

    def _secret(self, field: str) -> str:
        return self._secrets.get(secret_name(self._role, BROKER, field))

    def _next_expiry(self) -> datetime:
        now = self._clock.now().astimezone(EXCHANGE_TZ)
        expiry = datetime.combine(now.date(), _EXPIRY_TIME, EXCHANGE_TZ)
        return expiry if now < expiry else expiry + timedelta(days=1)


def _access_token(body: bytes) -> str:
    """data.access_token. The other secrets and personal details in the response are not kept."""
    token: object = None
    with contextlib.suppress(ValueError, KeyError, TypeError):
        token = json.loads(body)["data"]["access_token"]
    if not isinstance(token, str) or not token:
        raise SessionError("the token response was not understood")
    return token
