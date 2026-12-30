"""Secrets from environment variables (decision 12). Values are never logged or shown."""

from __future__ import annotations

import os
from collections.abc import Mapping

from trading.core.interfaces import SecretNotFound, SecretsProvider


class EnvSecretsProvider(SecretsProvider):
    """`name` is the environment variable. It is read on each call; no value is copied."""

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = os.environ if environ is None else environ

    def __repr__(self) -> str:
        return "EnvSecretsProvider()"

    def get(self, name: str) -> str:
        value = self._environ.get(name, "")
        if not value.strip():
            raise SecretNotFound(f"secret {name!r} is not set")
        return value
