"""Configuration schema tests (task card P0-3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from trading.core.config import ConfigError, load_config, parse_config
from trading.core.types import Mode

ROOT = Path(__file__).resolve().parents[1]
FAKE = "FAKE-SECRET-VALUE-123"

MINIMAL = """
mode: backtest
feed:
  name: replay
"""


def test_the_example_config_loads() -> None:
    config = load_config(ROOT / "config" / "example-backtest.yaml")
    assert config.mode is Mode.BACKTEST
    assert config.broker is not None and config.broker.name == "simulated"


def test_a_minimal_config_has_safe_defaults() -> None:
    config = parse_config(MINIMAL)
    assert config.broker is None
    assert config.strategies == ()
    assert config.storage.root == "data"
    assert config.storage.reference_db == "data/reference/instruments.sqlite"
    assert config.storage.market_data == "data/market"


def test_the_config_cannot_be_changed_after_loading() -> None:
    config = parse_config(MINIMAL)
    with pytest.raises(ValueError):
        config.mode = Mode.LIVE


@pytest.mark.parametrize(
    "extra",
    [
        "surprise: 1",
        "confirm_live: true",
        "storage:\n  namespace: live",
        "broker:\n  name: simulated\n  url: x",
    ],
)
def test_unknown_fields_are_rejected(extra: str) -> None:
    with pytest.raises(ConfigError):
        parse_config(MINIMAL + extra)


@pytest.mark.parametrize(
    "key",
    [
        "api_key",
        "token",
        "password",
        "secret",
        "access_token",
        "api_secret",
        "API_KEY",
        "apiKey",
        "api-secret",
        "kite_api_secret",
    ],
)
@pytest.mark.parametrize(
    "template",
    [
        "{key}: {value}\n",
        "broker:\n  name: simulated\n  {key}: {value}\n",
        "strategies:\n  - id: s1\n    type: toy\n    params:\n      {key}: {value}\n",
        "strategies:\n  - id: s1\n    type: toy\n    params:\n      a:\n        - b: 1\n"
        "          {key}: {value}\n",
    ],
)
def test_secret_fields_are_rejected_at_any_depth(key: str, template: str) -> None:
    with pytest.raises(ConfigError) as error:
        parse_config(MINIMAL + template.format(key=key, value=FAKE))
    assert key in str(error.value)
    assert "secret" in str(error.value)
    assert FAKE not in str(error.value) + repr(error.value)


def test_words_that_only_resemble_secret_fields_are_allowed() -> None:
    params = "strategies:\n  - id: s1\n    type: toy\n    params:\n      max_tokens_per_s: 5\n"
    assert parse_config(MINIMAL + params).strategies[0].params == {"max_tokens_per_s": 5}


def test_a_self_referencing_yaml_anchor_does_not_recurse_for_ever() -> None:
    params = "strategies:\n  - id: s1\n    type: toy\n    params: &loop\n      again: *loop\n"
    parse_config(MINIMAL + params)


@pytest.mark.parametrize(
    "text",
    [
        f"mode: {FAKE}\nfeed:\n  name: replay\n",
        f"mode: backtest\nfeed: {FAKE}\n",
        MINIMAL + f"broker:\n  name: simulated\n  trading_credentials: {FAKE}\n",
        MINIMAL + f"surprise: {FAKE}\n",
        MINIMAL + f"broken: [{FAKE}\n",  # not valid YAML
        MINIMAL + f"broken: '{FAKE}\n",
        f"- {FAKE}\n",  # not a mapping
        "",
    ],
)
def test_errors_do_not_echo_input_values(text: str, caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(ConfigError) as error:
        parse_config(text)
    assert FAKE not in str(error.value) + repr(error.value) + caplog.text
    # Nothing is chained either, so a logged traceback cannot show the input.
    assert error.value.__cause__ is None and error.value.__context__ is None


def test_python_tags_are_not_executed() -> None:
    with pytest.raises(ConfigError):
        parse_config(MINIMAL + "x: !!python/object/apply:os.getcwd []\n")


def test_a_missing_file_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="nothing.yaml"):
        load_config(tmp_path / "nothing.yaml")


FIXED = "lot_size_policy:\n  policy: fixed\n  values: {NIFTY: 65, SENSEX: 20}\n"


def test_lot_sizes_come_from_instrument_data_unless_a_policy_is_set() -> None:
    assert parse_config(MINIMAL).lot_size_policy is None


def test_a_fixed_lot_size_policy_is_read() -> None:
    policy = parse_config(MINIMAL + FIXED).lot_size_policy
    assert policy is not None
    assert (policy.policy, policy.values) == ("fixed", {"NIFTY": 65, "SENSEX": 20})


@pytest.mark.parametrize("value", ["0", "-65", "65.0", "65.5", "'65'", "true", "null"])
def test_a_lot_size_must_be_a_whole_number_above_zero(value: str) -> None:
    with pytest.raises(ConfigError, match="lot_size_policy.values.NIFTY"):
        parse_config(MINIMAL + FIXED.replace("65", value))


@pytest.mark.parametrize(
    "policy",
    [
        "{policy: latest, values: {NIFTY: 65}}",
        "{policy: fixed}",
        "{values: {NIFTY: 65}}",
        "{policy: fixed, values: {}}",
        "{policy: fixed, values: {'': 65}}",
        "{policy: fixed, values: {NIFTY: 65}, surprise: 1}",
        "fixed",
    ],
)
def test_an_unknown_or_incomplete_lot_size_policy_is_refused(policy: str) -> None:
    with pytest.raises(ConfigError, match="lot_size_policy"):
        parse_config(f"{MINIMAL}lot_size_policy: {policy}\n")


def test_the_hub_settings_have_defaults_and_can_be_set() -> None:
    assert parse_config(MINIMAL).hub.model_dump() == {
        "bar_grace_ms": 1000,
        "recent_ticks": 1000,
        "closed_bars": 500,
        "quote_max_age_ms": 5000,
    }
    assert parse_config(MINIMAL + "hub:\n  closed_bars: 20\n").hub.closed_bars == 20


@pytest.mark.parametrize(
    "line",
    [
        "bar_grace_ms: -1",
        "bar_grace_ms: 60000",
        "recent_ticks: 0",
        "recent_ticks: 1000001",
        "closed_bars: 0",
        "closed_bars: 1.5",
        "quote_max_age_ms: 0",
        "surprise: 1",
    ],
)
def test_an_impossible_hub_setting_is_refused(line: str) -> None:
    with pytest.raises(ConfigError, match="hub"):
        parse_config(MINIMAL + f"hub:\n  {line}\n")


def test_the_warm_up_length_has_a_default_and_can_be_set() -> None:
    assert parse_config(MINIMAL).features.warmup_bars == 500
    assert parse_config(MINIMAL + "features:\n  warmup_bars: 20\n").features.warmup_bars == 20


@pytest.mark.parametrize("line", ["warmup_bars: 0", "warmup_bars: 1.5", "surprise: 1"])
def test_an_impossible_feature_setting_is_refused(line: str) -> None:
    with pytest.raises(ConfigError, match="features"):
        parse_config(MINIMAL + f"features:\n  {line}\n")

RESOLVER = """
resolver:
  spot_instruments: {NIFTY: "NSE:NIFTY50"}
  next_expiry_below_days: 0
  spot_max_age_seconds: 120
"""


def test_the_resolver_settings_are_read_and_are_optional() -> None:
    assert parse_config(MINIMAL).resolver is None
    resolver = parse_config(MINIMAL + RESOLVER).resolver
    assert resolver is not None
    assert resolver.spot_instruments == {"NIFTY": "NSE:NIFTY50"}
    assert (resolver.next_expiry_below_days, resolver.spot_max_age_seconds) == (0, 120)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('{NIFTY: "NSE:NIFTY50"}', "{}"),
        ('{NIFTY: "NSE:NIFTY50"}', '{NIFTY: ""}'),
        ("next_expiry_below_days: 0", "next_expiry_below_days: -1"),
        ("next_expiry_below_days: 0", "next_expiry_below_days: 1.0"),
        ("spot_max_age_seconds: 120", "spot_max_age_seconds: 0"),
        ("  next_expiry_below_days: 0\n", ""),
    ],
)
def test_an_impossible_resolver_setting_is_refused(old: str, new: str) -> None:
    with pytest.raises(ConfigError, match="resolver"):
        parse_config(MINIMAL + RESOLVER.replace(old, new))
