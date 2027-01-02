"""Run configuration: a pure schema (spec sections 4.6 and 5.1).

Mode is just a field here; the profile guards are in app/profiles.py. A config can never carry a
secret: credentials are referred to by the name of a credential set. Errors name the field and the
problem, never the value.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import time
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    model_validator,
)

from trading.core.errors import SafeMessageError
from trading.core.types import InstrumentKind, Mode

# Compared with the end of a key, ignoring case, '_' and '-'. So access_token, apiKey and
# kite_api_secret are all refused.
_SECRET_ENDINGS = ("apikey", "token", "password", "secret")

Name = Annotated[str, Field(min_length=1)]
CredentialSetName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]


class ConfigError(SafeMessageError):
    """The configuration cannot be used."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class FeedConfig(_Model):
    name: Name
    data_credentials: CredentialSetName | None = None  # read-only market data


class BrokerConfig(_Model):
    name: Name
    trading_credentials: CredentialSetName | None = None


class StorageConfig(_Model):
    root: str = "data"  # the profile decides the folder below it
    # Shared by all runs, outside the run folders. Runs read it; only the daily refresh writes.
    reference_db: str = "data/reference/instruments.sqlite"
    # Ticks and 1m bars. Shared like the reference database: only the importer and the end-of-day
    # compaction write.
    market_data: str = "data/market"


class HubConfig(_Model):
    """Market data hub (card P2-2). The two times are unmeasured starting values."""

    bar_grace_ms: Annotated[int, Field(ge=0, lt=60_000)] = 1000  # after a bar boundary
    recent_ticks: Annotated[int, Field(gt=0, le=1_000_000)] = 1000  # per instrument
    closed_bars: Annotated[int, Field(gt=0, le=100_000)] = 500  # per instrument and timeframe
    quote_max_age_ms: Annotated[int, Field(gt=0)] = 5000  # for a mid price


class FeatureConfig(_Model):
    """Feature engine (card P3-4, decision 86)."""

    # A series is warmed with this many bars, or more if a feature needs more. Not more than
    # hub.closed_bars.
    warmup_bars: Annotated[int, Field(gt=0, le=100_000)] = 500


class StrategyConfig(_Model):
    id: Name
    type: Name
    params: dict[str, Any] = Field(default_factory=dict)


class LotSizePolicy(_Model):
    """Lot sizes stated by the run, instead of instrument data. Backtest only (decision 52)."""

    policy: Literal["fixed"]
    # Underlying name to lot size. strict: '65', 65.0 and true are not whole numbers.
    values: dict[Name, Annotated[int, Field(strict=True, gt=0)]] = Field(min_length=1)


class ResolverConfig(_Model):
    """Contract resolver (card P5-1, decision 113). No value has a default."""

    # Underlying name to the instrument whose price is its spot, e.g. NIFTY: NSE:NIFTY50.
    spot_instruments: dict[Name, Name] = Field(min_length=1)
    # With fewer calendar days than this left to the expiry, an entry takes the next one.
    next_expiry_below_days: Annotated[int, Field(strict=True, ge=0)]
    spot_max_age_seconds: Annotated[int, Field(strict=True, gt=0)]


def _decimal_text(value: object) -> object:
    if not isinstance(value, str | Decimal):
        raise ValueError("write the number as a string, so that it is exact")
    return value


Amount = Annotated[Decimal, BeforeValidator(_decimal_text)]


class SimulatorConfig(_Model):
    """The simulated broker (card P5-4, decisions 114 and 115). The values are assumptions of
    the run, not facts of an exchange.
    """

    # Against the order, per side and instrument class. For options in premium points (points of
    # the option's price), not index points.
    slippage_points: dict[InstrumentKind, Annotated[Amount, Field(ge=0)]] = Field(min_length=1)
    capital: Annotated[Amount, Field(gt=0)]  # what buys are checked against
    # Underlying name to the most units one order may have.
    freeze_quantity: dict[Name, Annotated[int, Field(strict=True, gt=0)]] = Field(min_length=1)
    fill_delay_bars: Annotated[int, Field(strict=True, ge=0)] = 0
    # From the end of the signal bar; an entry with no fill by then is cancelled.
    entry_wait_seconds: Annotated[int, Field(strict=True, gt=0)] = 120
    costs_file: Name = "config/costs.yaml"

    @model_validator(mode="after")
    def _some_bar_can_fill(self) -> Self:
        if self.fill_delay_bars * 60 >= self.entry_wait_seconds:
            raise ValueError("with this fill delay no entry could fill within its wait")
        return self


def _clock_time(value: object) -> object:
    # Unquoted, YAML reads 15:00 as the number 900, which would be taken as seconds.
    if not isinstance(value, time) and not (
        isinstance(value, str) and re.fullmatch(r"\d\d:\d\d", value)
    ):
        raise ValueError('write a time as "HH:MM", in quotes')
    return value


ClockTime = Annotated[time, BeforeValidator(_clock_time)]
Count = Annotated[int, Field(strict=True, gt=0)]
Loss = Annotated[Amount, Field(gt=0)]


class TradingWindow(_Model):
    """Exchange time. Entries from `start`, and before `end`."""

    start: ClockTime
    end: ClockTime

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.start >= self.end:
            raise ValueError("the window must start before it ends")
        return self


class RiskConfig(_Model):
    """The risk engine's limits (card P5-2). No value has a default: None is not set, and that
    check is not made. Paper and live do not start with any of them unset. A limit on entries
    never holds back an order that only reduces a position.
    """

    max_order_lots: Count | None = None
    max_position_lots_per_strategy: Count | None = None
    max_position_lots: Count | None = None  # of the whole account
    # Money lost today; reaching it is enough.
    max_daily_loss_per_strategy: Loss | None = None
    max_daily_loss: Loss | None = None
    # What reaching a daily loss limit does (owner, 2 January 2027). lockout_day: no more entries
    # that day (the strategy's, or for the account everyone's), exits allowed. kill_switch: the
    # account's limit triggers the kill switch, and a strategy's blocks its entries while over it.
    daily_loss_action: Literal["lockout_day", "kill_switch"] | None = None
    max_quote_age_seconds: Count | None = None  # since the close of the last 1m bar
    max_orders_per_minute: Count | None = None
    trading_window: TradingWindow | None = None
    # Underlying name to the most units one order may have; a larger one is sliced.
    freeze_quantity: dict[Name, Count] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _a_loss_limit_has_an_action(self) -> Self:
        limits = (self.max_daily_loss, self.max_daily_loss_per_strategy)
        if self.daily_loss_action is None and any(limit is not None for limit in limits):
            raise ValueError("daily_loss_action is required with a daily loss limit")
        return self
    safety_net_time: ClockTime | None = None  # exchange time; what is held is closed then
    flatten_on_kill: StrictBool | None = None  # whether the kill switch also closes what is held

    def missing_limits(self) -> list[str]:
        return [name for name in type(self).model_fields if getattr(self, name) is None]


class RunConfig(_Model):
    mode: Mode
    feed: FeedConfig
    broker: BrokerConfig | None = None  # the order broker
    storage: StorageConfig = StorageConfig()
    calendar_dir: str = "config/calendars"
    hub: HubConfig = HubConfig()
    features: FeatureConfig = FeatureConfig()
    strategies: tuple[StrategyConfig, ...] = ()
    lot_size_policy: LotSizePolicy | None = None  # None: lot sizes come from instrument data
    resolver: ResolverConfig | None = None  # required when intents are to be resolved
    simulator: SimulatorConfig | None = None  # None: no order broker is simulated
    risk: RiskConfig | None = None  # None: no risk engine; paper and live need one

    @model_validator(mode="before")
    @classmethod
    def _no_secrets(cls, data: object) -> object:
        path = _find_secret_field(data, (), set())
        if path is not None:
            raise ValueError(
                f"field '{'.'.join(path)}' looks like a secret; "
                "refer to a credential set by name instead"
            )
        return data


def _find_secret_field(
    node: object, path: tuple[str, ...], seen: set[int]
) -> tuple[str, ...] | None:
    if not isinstance(node, Mapping | list | tuple) or id(node) in seen:
        return None
    seen.add(id(node))  # YAML anchors can make a structure contain itself
    items = node.items() if isinstance(node, Mapping) else enumerate(node)
    for key, value in items:
        here = (*path, str(key))
        if str(key).lower().replace("_", "").replace("-", "").endswith(_SECRET_ENDINGS):
            return here
        found = _find_secret_field(value, here, seen)
        if found is not None:
            return found
    return None


def parse_config(text: str) -> RunConfig:
    # Every error is raised outside its except block, so that no exception carrying the input
    # is chained to it.
    problem = ""
    data: object = None
    try:
        data = yaml.safe_load(text)
    except Exception as error:  # the parser's messages quote the source
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = f"not valid YAML{where}"
    if not problem and not isinstance(data, dict):
        problem = "the config must be a mapping of fields"
    if not problem:
        try:
            return RunConfig.model_validate(data)
        except ValidationError as error:
            problem = "; ".join(
                f"{'.'.join(map(str, item['loc'])) or 'config'}: {item['msg']}"
                for item in error.errors(include_input=False, include_url=False)
            )
    raise ConfigError(problem)


def load_config(path: Path) -> RunConfig:
    text = problem = ""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        problem = f"cannot read {path}: {type(error).__name__}"
    if problem:
        raise ConfigError(problem)
    return parse_config(text)
