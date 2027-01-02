"""The contract resolver (spec 5.9, card P5-1): one intent into one contract, once.

An entry names what it wants (an InstrumentSpec); the resolver picks the expiry from the calendar,
the strike from the candidates, and the quantity from the lot size. An exit names the held
instrument and passes through with its lot size: no spot and no rules.

The candidates come from a CandidateStrikes that the composition root passes in. It also says what
its data allows, so nothing here knows how the run gets its prices.

Reasons of a rejection hold no price and no other data value.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Protocol

from trading.core.calendar import CalendarError
from trading.core.clock import EXCHANGE_TZ
from trading.core.config import ResolverConfig
from trading.core.events import OrderIntent, ResolutionReject, ResolvedOrder
from trading.core.interfaces import (
    Calendar,
    ContractResolver,
    InstrumentError,
    InstrumentMaster,
    MarketDataView,
)
from trading.core.models import InstrumentRecord, ResolutionResult
from trading.core.types import (
    AbsoluteStrike,
    AtmOffset,
    DeltaTarget,
    ExpiryRule,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    OptionType,
    PremiumTarget,
    Timeframe,
)
from trading.execution.tags import order_tag

_MINUTE = Timeframe("1m")
# Card D-1, fixed: a farther ATM in a bar replay is a hole in the data, not a choice.
_MAX_ATM_DISTANCE = Decimal(100)

_log = logging.getLogger(__name__)

# The end of the first 1m bar of a contract on a day, or None if it has none.
FirstBarEnd = Callable[[InstrumentId, date], datetime | None]


class CandidateStrikes(Protocol):
    """The strikes an entry may choose from, and what the data behind them allows."""

    @property
    def max_atm_distance(self) -> Decimal | None:
        """How far the ATM strike may be from spot, or None for any distance."""

    @property
    def premium_targets(self) -> bool:
        """Whether there are quote mids, which a premium target needs."""

    def strikes(
        self, underlying: str, expiry: date, opt_type: OptionType, now: datetime
    ) -> Sequence[Decimal]:
        """Ascending. Raises InstrumentError if the expiry has no listed strike."""


class ListedStrikes:
    """Every listed strike of the side. Not for a replay of stored bars: it would look ahead."""

    max_atm_distance: Decimal | None = None
    premium_targets = True

    def __init__(self, master: InstrumentMaster) -> None:
        self._master = master

    def strikes(
        self, underlying: str, expiry: date, opt_type: OptionType, now: datetime
    ) -> Sequence[Decimal]:
        day = now.astimezone(EXCHANGE_TZ).date()
        return tuple(
            strike
            for strike in self._master.strikes(underlying, expiry, day)
            if self._master.contract(underlying, expiry, strike, opt_type) is not None
        )


class TradedStrikes:
    """For a replay of stored bars (card D-1): the strikes with a bar closed by now, today."""

    max_atm_distance: Decimal | None = _MAX_ATM_DISTANCE
    premium_targets = False

    def __init__(self, master: InstrumentMaster, first_bar_end: FirstBarEnd) -> None:
        self._master = master
        self._listed = ListedStrikes(master)
        self._first_bar_end = first_bar_end

    def strikes(
        self, underlying: str, expiry: date, opt_type: OptionType, now: datetime
    ) -> Sequence[Decimal]:
        day = now.astimezone(EXCHANGE_TZ).date()
        found = []
        for strike in self._listed.strikes(underlying, expiry, opt_type, now):
            instrument_id = self._master.contract(underlying, expiry, strike, opt_type)
            assert instrument_id is not None
            end = self._first_bar_end(instrument_id, day)
            if end is not None and end <= now:
                found.append(strike)
        return tuple(found)


class _Rejected(Exception):
    pass


class Resolver(ContractResolver):
    def __init__(
        self,
        *,
        master: InstrumentMaster,
        calendar: Calendar,
        market: MarketDataView,
        candidates: CandidateStrikes,
        settings: ResolverConfig,
        records: Iterable[InstrumentRecord] = (),
        fixed_lots: Mapping[str, int] | None = None,
    ) -> None:
        """`fixed_lots` is the run's lot size policy (decision 43), by underlying; with it,
        `records` must hold every contract that may be exited. Without it the lot size is that
        of the instrument master on the day.
        """
        self._master = master
        self._calendar = calendar
        self._market = market
        self._candidates = candidates
        self._settings = settings
        self._fixed_lots = None if fixed_lots is None else dict(fixed_lots)
        self._records = {r.instrument_id: r for r in records}
        self._max_spot_age = timedelta(seconds=settings.spot_max_age_seconds)

    def resolve(self, intent: OrderIntent, now: datetime) -> ResolutionResult:
        try:
            return self._resolve(intent, now)
        except (_Rejected, InstrumentError, CalendarError) as error:
            reason = str(error)
        _log.warning("intent %s not resolved: %s", intent.intent_id, reason)
        return ResolutionReject(ts=now, intent_id=intent.intent_id, reason=reason)

    def _resolve(self, intent: OrderIntent, now: datetime) -> ResolvedOrder:
        spot: Decimal | None = None
        matched: Decimal | None = None
        spec = intent.spec
        if spec is None:
            assert intent.instrument_id is not None  # OrderIntent holds exactly one of the two
            instrument_id = intent.instrument_id
            lot_size = self._lot_size(instrument_id, now)
        else:
            instrument_id, spot, matched = self._choose(spec, now)
            lot_size = self._lot_size(instrument_id, now, spec.underlying)
        return ResolvedOrder(
            ts=now,
            intent=intent,
            instrument_id=instrument_id,
            quantity=intent.lots * lot_size,
            lot_size=lot_size,
            client_tag=order_tag(intent.intent_id),
            spot_at_resolution=spot,
            matched_value=matched,
        )

    def _choose(
        self, spec: InstrumentSpec, now: datetime
    ) -> tuple[InstrumentId, Decimal, Decimal | None]:
        opt_type, expiry_rule, rule = spec.opt_type, spec.expiry_rule, spec.strike_rule
        if spec.kind is not InstrumentKind.OPT:
            raise _Rejected("only an option spec is resolved")
        assert opt_type is not None and expiry_rule is not None and rule is not None
        if isinstance(rule, DeltaTarget):
            raise _Rejected("DeltaTarget needs a Greeks provider, and there is none")
        if isinstance(rule, PremiumTarget) and not self._candidates.premium_targets:
            raise _Rejected("PremiumTarget is refused in a bar replay: there are no quote mids")
        spot = self._spot(spec.underlying, now)
        expiry = self._expiry(spec.underlying, expiry_rule, now)
        strikes = self._candidates.strikes(spec.underlying, expiry, opt_type, now)
        if not strikes:
            raise _Rejected("there is no candidate strike for this expiry and side")

        def contract(strike: Decimal) -> InstrumentId:
            found = self._master.contract(spec.underlying, expiry, strike, opt_type)
            if found is None:
                raise _Rejected("the strike is not listed")
            return found

        matched: Decimal | None = None
        match rule:
            case AbsoluteStrike(strike):
                if strike not in strikes:
                    raise _Rejected("the strike is not listed, or has not traded yet today")
            case AtmOffset(steps):
                # The lower strike of a tie, since (distance, strike) is smallest there.
                atm = min(range(len(strikes)), key=lambda i: (abs(strikes[i] - spot), strikes[i]))
                limit = self._candidates.max_atm_distance
                if limit is not None and abs(strikes[atm] - spot) > limit:
                    raise _Rejected(f"the ATM strike is more than {limit} points from spot")
                if not 0 <= atm + steps < len(strikes):
                    raise _Rejected("the step is outside the strike list")
                strike = strikes[atm + steps]
            case PremiumTarget(premium, tolerance):
                quoted = [
                    (abs(mid - premium), each, mid)
                    for each in strikes
                    if (mid := self._market.mid(contract(each))) is not None
                ]
                if not quoted:
                    raise _Rejected("no candidate strike has a fresh quote")
                distance, strike, matched = min(quoted)
                if distance > tolerance:
                    raise _Rejected("no premium is within the tolerance")
        return contract(strike), spot, matched

    def _spot(self, underlying: str, now: datetime) -> Decimal:
        instrument_id = self._settings.spot_instruments.get(underlying)
        if instrument_id is None:
            raise _Rejected("the underlying has no spot instrument")
        spot_id = InstrumentId(instrument_id)
        tick = self._market.latest(spot_id)
        if tick is not None:
            price, at = tick.price, tick.ts
        else:  # a replay of stored bars has no ticks (decision 80)
            bars = self._market.bars(spot_id, _MINUTE, 1)
            if not bars:
                raise _Rejected("there is no spot price")
            price, at = bars[-1].close, bars[-1].end_ts
        if now - at > self._max_spot_age:
            raise _Rejected("the spot price is stale")
        return price

    def _expiry(self, underlying: str, rule: ExpiryRule, now: datetime) -> date:
        expiry = self._calendar.next_expiry(underlying, rule, now)
        left = (expiry - now.astimezone(EXCHANGE_TZ).date()).days
        if isinstance(rule, date) or left >= self._settings.next_expiry_below_days:
            return expiry
        series = "weekly_nearest" if rule.startswith("weekly") else "monthly_nearest"
        # Asked late on the expiry day, the calendar counts from the day after it.
        return self._calendar.next_expiry(
            underlying, series, datetime.combine(expiry, time(23, 59), EXCHANGE_TZ)
        )

    def _lot_size(
        self, instrument_id: InstrumentId, now: datetime, underlying: str | None = None
    ) -> int:
        day = now.astimezone(EXCHANGE_TZ).date()
        if self._fixed_lots is None:
            return self._master.lot_size(instrument_id, day)  # refuses an expired contract
        record = self._records.get(instrument_id)
        if record is not None and record.expiry is not None and record.expiry < day:
            raise _Rejected("the contract has expired")
        name = underlying or (None if record is None else record.underlying)
        lot_size = None if name is None else self._fixed_lots.get(name)
        if lot_size is None:
            raise _Rejected("the lot size policy has no lot for this contract")
        return lot_size
