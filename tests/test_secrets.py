"""Secrets provider tests (task card P0-3). All values are fake."""

from __future__ import annotations

import logging

import pytest

from trading.core.env_secrets import EnvSecretsProvider
from trading.core.interfaces import SecretNotFound, SecretsProvider

FAKE = "FAKE-SECRET-VALUE-123"


def test_reads_an_environment_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRADING_TEST_SECRET", FAKE)
    provider: SecretsProvider = EnvSecretsProvider()
    assert provider.get("TRADING_TEST_SECRET") == FAKE


@pytest.mark.parametrize("environ", [{}, {"NAME": ""}, {"NAME": "   "}])
def test_a_missing_or_empty_variable_is_not_found(environ: dict[str, str]) -> None:
    with pytest.raises(SecretNotFound, match="NAME"):
        EnvSecretsProvider(environ).get("NAME")


def test_values_appear_in_no_repr_log_or_exception(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    provider = EnvSecretsProvider({"PRESENT": FAKE})
    assert provider.get("PRESENT") == FAKE
    with pytest.raises(SecretNotFound) as error:
        provider.get("ABSENT")
    shown = repr(provider) + str(provider) + str(error.value) + repr(error.value) + caplog.text
    assert FAKE not in shown
    assert error.value.__context__ is None
