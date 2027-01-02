"""Shared value types, enums, canonical instrument IDs and strategy specs.

This module has no dependencies on other project modules. Everything else may import it.
Spec references: sections 4.3 (identifiers), 4.4 (numbers), 5.7 (Need), 5.9 (strike rules).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import NewType

# --- Identifier types -------------------------------------------------------------------
# InstrumentId is the ONLY instrument identifier allowed inside the core. Broker symbols and
# tokens exist only inside broker adapters and the instrument master.
InstrumentId = NewType("InstrumentId", str)
BrokerName = NewType("BrokerName", str)  # 'zerodha', 'upstox', 'simulated'
StrategyId = NewType("StrategyId", str)
Timeframe = NewType("Timeframe", str)  # '1m', '5m', '15m', '1d'

# Expiry rules are data: 'weekly_nearest', 'weekly_next', 'monthly_nearest',
# 'monthly_next_distinct', or an explicit date.
ExpiryRule = str | date


class Mode(StrEnum):
    BACKTEST = "backtest"
    PAPER = "paper"
    LIVE = "live"
    RECORD = "record"


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OptionType(StrEnum):
    CE = "CE"
    PE = "PE"


class InstrumentKind(StrEnum):
    EQ = "EQ"
    IDX = "IDX"
    FUT = "FUT"
    OPT = "OPT"


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"
    STOP_LIMIT = "STOP_LIMIT"


class OrderStatus(StrEnum):
    """Legal transitions: NEW -> SUBMITTED -> PARTIAL -> FILLED, or -> CANCELLED / REJECTED."""

    NEW = "NEW"
    SUBMITTED = "SUBMITTED"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class BarDataset(StrEnum):
    """Stored bars of different origins are kept apart (spec 5.14)."""

    BUILT = "built"  # from our journal, by the hub's code
    BROKER_HISTORY = "broker_history"
    OPTION_HISTORY = "option_history"  # bought or collected data, for research (card P5-7)


class SessionKind(StrEnum):
    """What sort of trading session a day has."""

    REGULAR = "regular"
    MUHURAT = "muhurat"
    DR_DRILL = "dr_drill"  # a scheduled disaster-recovery session


class FeedState(StrEnum):
    CONNECTED = "CONNECTED"
    DEGRADED = "DEGRADED"
    DISCONNECTED = "DISCONNECTED"


class SessionState(StrEnum):
    VALID = "VALID"
    EXPIRING = "EXPIRING"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"
    OPERATOR_NEEDED = "OPERATOR_NEEDED"


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


# --- Canonical instrument IDs -----------------------------------------------------------
# Equity / index:  NSE:RELIANCE, NSE:NIFTY50, BSE:SENSEX
# Future:          NFO:NIFTY:FUT:2026-12-31
# Option:          NFO:NIFTY:OPT:2026-12-29:26000:CE
# IDs are built from structured fields, never from broker symbol strings.


def format_strike(strike: Decimal) -> str:
    """Render a strike without trailing zeros: Decimal('26000.0') becomes '26000'."""
    return format(strike.normalize(), "f")


def cash_id(exchange: str, symbol: str) -> InstrumentId:
    """Equity or index (spot) instrument."""
    return InstrumentId(f"{exchange}:{symbol}")


def future_id(exchange: str, underlying: str, expiry: date) -> InstrumentId:
    return InstrumentId(f"{exchange}:{underlying}:FUT:{expiry.isoformat()}")


def option_id(
    exchange: str,
    underlying: str,
    expiry: date,
    strike: Decimal,
    opt_type: OptionType,
) -> InstrumentId:
    return InstrumentId(
        f"{exchange}:{underlying}:OPT:{expiry.isoformat()}:{format_strike(strike)}:{opt_type.value}"
    )


def feature_key(instrument: InstrumentId, timeframe: Timeframe, feature: str) -> str:
    """Registry key for a feature series, e.g. 'NSE:NIFTY50|5m|supertrend(10,3)'."""
    return f"{instrument}|{timeframe}|{feature}"


# --- Strike rules (resolver input) ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AbsoluteStrike:
    strike: Decimal


@dataclass(frozen=True, slots=True)
class AtmOffset:
    """ATM plus or minus `steps` positions in the actual listed strike list."""

    steps: int


@dataclass(frozen=True, slots=True)
class PremiumTarget:
    """Closest strike by option mid price. Rejected if no strike is within `tolerance`."""

    premium: Decimal
    tolerance: Decimal


@dataclass(frozen=True, slots=True)
class DeltaTarget:
    """Closest strike by absolute delta. Needs a GreeksProvider. Rejected beyond `tolerance`."""

    delta: Decimal
    tolerance: Decimal


StrikeRule = AbsoluteStrike | AtmOffset | PremiumTarget | DeltaTarget


@dataclass(frozen=True, slots=True)
class InstrumentSpec:
    """A symbolic instrument description. Strategies emit this, never an option ID."""

    underlying: str
    kind: InstrumentKind
    opt_type: OptionType | None = None
    expiry_rule: ExpiryRule | None = None
    strike_rule: StrikeRule | None = None

    def __post_init__(self) -> None:
        if self.kind is InstrumentKind.OPT and (
            self.opt_type is None or self.expiry_rule is None or self.strike_rule is None
        ):
            raise ValueError("An OPT spec needs opt_type, expiry_rule and strike_rule")
        if self.kind is InstrumentKind.FUT and self.expiry_rule is None:
            raise ValueError("A FUT spec needs expiry_rule")


@dataclass(frozen=True, slots=True)
class Need:
    """What a strategy needs from the data layer. The feature engine merges all Needs."""

    instrument: InstrumentId
    timeframe: Timeframe
    features: tuple[str, ...] = ()
