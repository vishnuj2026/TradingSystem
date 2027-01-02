"""The contract resolver (task card P5-1). Instruments, bars and quotes are made up; the expiry
dates are those of the calendar in config/calendars.

NIFTY's weekly expiry is a Tuesday. In 2026, 3 March and 31 March are holidays, so those weeks
expire on the Monday.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from trading.core.calendar import load_calendar
from trading.core.clock import EXCHANGE_TZ
from trading.core.config import ResolverConfig
from trading.core.events import BarEvent, OrderIntent, ResolutionReject, ResolvedOrder, TickEvent
from trading.core.models import InstrumentRecord, InstrumentSnapshot
from trading.core.types import (
    AbsoluteStrike,
    AtmOffset,
    BrokerName,
    DeltaTarget,
    ExpiryRule,
    InstrumentId,
    InstrumentKind,
    InstrumentSpec,
    OptionType,
    PremiumTarget,
    Side,
    StrategyId,
    StrikeRule,
    Timeframe,
)
from trading.execution.resolver import (
    CandidateStrikes,
    ListedStrikes,
    Resolver,
    TradedStrikes,
)
from trading.execution.tags import order_tag
from trading.instruments.master import SnapshotInstrumentMaster

CALENDAR = load_calendar(Path(__file__).resolve().parents[1] / "config" / "calendars")
SPOT = InstrumentId("NSE:NIFTY50")
# Uneven on purpose: 100, 50, 150 and 200 points apart.
STRIKES = ("24800", "24900", "24950", "25100", "25300")
EXPIRIES = (
    date(2026, 1, 6),
    date(2026, 1, 13),
    date(2026, 1, 20),
    date(2026, 1, 27),
    date(2026, 2, 3),
    date(2026, 2, 24),
    date(2026, 3, 2),
    date(2026, 3, 10),
    date(2026, 3, 30),
)
LOT = 75


def option(expiry: date, strike: str, opt: OptionType) -> InstrumentId:
    return InstrumentId(f"NFO:NIFTY:{expiry.isoformat()}:{strike}:{opt.value}")


def records(skip: Iterable[InstrumentId] = ()) -> list[InstrumentRecord]:
    left_out = set(skip)
    out = [
        InstrumentRecord(
            instrument_id=SPOT, kind=InstrumentKind.IDX, exchange="NSE", underlying="NIFTY",
            expiry=None, strike=None, opt_type=None, isin=None, lot_size=1,
            tick_size=Decimal("0.05"), valid_from=date(2025, 1, 1), valid_to=None, brokers=(),
        )
    ]
    out += [
        InstrumentRecord(
            instrument_id=option(expiry, strike, opt), kind=InstrumentKind.OPT, exchange="NFO",
            underlying="NIFTY", expiry=expiry, strike=Decimal(strike), opt_type=opt, isin=None,
            lot_size=LOT, tick_size=Decimal("0.05"), valid_from=date(2025, 1, 1), valid_to=None,
            brokers=(),
        )
        for expiry in EXPIRIES
        for strike in STRIKES
        for opt in (OptionType.CE, OptionType.PE)
        if option(expiry, strike, opt) not in left_out
    ]
    return out


def moment(day: date, hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=EXCHANGE_TZ)


MON = date(2026, 1, 5)
NOW = moment(MON, 10, 0, 1)
NOW_BAR = moment(MON, 10, 0)  # the end of the bar the intents are decided on
ATM = AtmOffset(0)


class Market:
    """A made-up hub: latest ticks, closed 1m bars and quote mids."""

    def __init__(
        self,
        spot: str | None = "25000",
        *,
        bar_end: datetime = NOW_BAR,
        tick: tuple[str, datetime] | None = None,
        mids: Mapping[InstrumentId, str] | None = None,
    ) -> None:
        self.closes = [] if spot is None else [(Decimal(spot), bar_end)]
        self.tick = tick
        self.mids = {i: Decimal(v) for i, v in (mids or {}).items()}

    def latest(self, instrument_id: InstrumentId) -> TickEvent | None:
        if self.tick is None or instrument_id != SPOT:
            return None
        price, ts = self.tick
        return TickEvent(
            ts=ts, instrument_id=SPOT, price=Decimal(price), volume_delta=0, recv_ts=ts,
            source=BrokerName("replay"),
        )

    def recent(self, instrument_id: InstrumentId, n: int) -> Sequence[TickEvent]:
        return ()

    def bars(
        self, instrument_id: InstrumentId, timeframe: Timeframe, n: int
    ) -> Sequence[BarEvent]:
        if instrument_id != SPOT or timeframe != "1m":
            return ()
        return [
            BarEvent(
                ts=end, instrument_id=SPOT, timeframe=timeframe, open=close, high=close,
                low=close, close=close, volume=0, start_ts=end - timedelta(minutes=1), end_ts=end,
            )
            for close, end in self.closes[-n:]
        ]

    def mid(self, instrument_id: InstrumentId) -> Decimal | None:
        return self.mids.get(instrument_id)


def resolver(
    market: Market | None = None,
    *,
    candidates: CandidateStrikes | None = None,
    skip: Iterable[InstrumentId] = (),
    next_below: int = 0,
    fixed_lots: Mapping[str, int] | None = None,
) -> Resolver:
    held = records(skip)
    master = SnapshotInstrumentMaster(InstrumentSnapshot("made-up", NOW, tuple(held)))
    settings = ResolverConfig(
        spot_instruments={"NIFTY": SPOT},
        next_expiry_below_days=next_below,
        spot_max_age_seconds=120,
    )
    return Resolver(
        master=master,
        calendar=CALENDAR,
        market=market or Market(),
        candidates=candidates or ListedStrikes(master),
        settings=settings,
        records=held,
        fixed_lots=fixed_lots,
    )


def traded(
    first_bars: Mapping[InstrumentId, datetime], market: Market | None = None, **more: object
) -> Resolver:
    """A resolver over a bar replay: only contracts with a first bar in `first_bars` traded."""
    master = SnapshotInstrumentMaster(InstrumentSnapshot("made-up", NOW, tuple(records())))

    def first_bar_end(instrument_id: InstrumentId, day: date) -> datetime | None:
        found = first_bars.get(instrument_id)
        return found if found is not None and found.astimezone(EXCHANGE_TZ).date() == day else None

    return resolver(market, candidates=TradedStrikes(master, first_bar_end))


def intent(
    strike_rule: StrikeRule = ATM,
    *,
    expiry: ExpiryRule = "weekly_nearest",
    opt: OptionType = OptionType.CE,
    underlying: str = "NIFTY",
    lots: int = 2,
    kind: InstrumentKind = InstrumentKind.OPT,
) -> OrderIntent:
    return OrderIntent(
        ts=NOW, intent_id="st|made-up|entry", strategy_id=StrategyId("st"), side=Side.BUY,
        lots=lots,
        spec=InstrumentSpec(
            underlying=underlying, kind=kind, opt_type=opt, expiry_rule=expiry,
            strike_rule=strike_rule,
        ),
    )


def exit_of(instrument_id: InstrumentId) -> OrderIntent:
    return OrderIntent(
        ts=NOW, intent_id="st|made-up|exit", strategy_id=StrategyId("st"), side=Side.SELL,
        lots=2, instrument_id=instrument_id,
    )


def order(found: object) -> ResolvedOrder:
    assert isinstance(found, ResolvedOrder), found
    return found


def reason(found: object) -> str:
    assert isinstance(found, ResolutionReject), found
    assert found.intent_id.startswith("st|made-up")
    return found.reason


# --- The resolved order -----------------------------------------------------------------


def test_an_entry_becomes_one_contract_with_its_quantity_and_tag() -> None:
    asked = intent()
    found = order(resolver().resolve(asked, NOW))
    assert found.instrument_id == option(date(2026, 1, 6), "24950", OptionType.CE)
    assert (found.lot_size, found.quantity) == (LOT, 2 * LOT)
    assert found.client_tag == order_tag(asked.intent_id)
    assert found.spot_at_resolution == Decimal(25000)
    assert found.matched_value is None
    assert found.intent is asked and found.ts == NOW


def test_the_same_intent_resolves_the_same_way_twice() -> None:
    assert resolver().resolve(intent(), NOW) == resolver().resolve(intent(), NOW)


# --- Expiry -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rule", "now", "expiry"),
    [
        ("weekly_nearest", moment(MON, 10, 0), date(2026, 1, 6)),
        ("weekly_next", moment(MON, 10, 0), date(2026, 1, 13)),
        ("monthly_nearest", moment(MON, 10, 0), date(2026, 1, 27)),
        ("monthly_next_distinct", moment(date(2026, 1, 19), 10, 0), date(2026, 2, 24)),
        (date(2026, 1, 20), moment(MON, 10, 0), date(2026, 1, 20)),
        # A holiday week: the Tuesday is closed, so the week expires on the Monday.
        ("weekly_nearest", moment(date(2026, 2, 27), 10, 0), date(2026, 3, 2)),
        # Expiry day, before the close and after it.
        ("weekly_nearest", moment(date(2026, 1, 6), 10, 0), date(2026, 1, 6)),
        ("weekly_nearest", moment(date(2026, 1, 6), 15, 31), date(2026, 1, 13)),
    ],
)
def test_each_expiry_rule(rule: ExpiryRule, now: datetime, expiry: date) -> None:
    found = order(resolver(Market(bar_end=now)).resolve(intent(expiry=rule), now))
    assert found.instrument_id == option(expiry, "24950", OptionType.CE)


@pytest.mark.parametrize(
    ("value", "rule", "day", "expiry"),
    [
        (0, "weekly_nearest", date(2026, 1, 6), date(2026, 1, 6)),
        (1, "weekly_nearest", date(2026, 1, 6), date(2026, 1, 13)),
        (1, "weekly_nearest", date(2026, 1, 5), date(2026, 1, 6)),  # one day left: not below 1
        (2, "weekly_nearest", date(2026, 1, 5), date(2026, 1, 13)),
        # Calendar days: Friday is 4 days before Tuesday.
        (4, "weekly_nearest", date(2026, 1, 9), date(2026, 1, 13)),
        (5, "weekly_nearest", date(2026, 1, 9), date(2026, 1, 20)),
        (1, "weekly_next", date(2026, 1, 5), date(2026, 1, 13)),
        (1, "monthly_nearest", date(2026, 1, 27), date(2026, 2, 24)),
        (1, date(2026, 1, 6), date(2026, 1, 6), date(2026, 1, 6)),  # a named date is kept
    ],
)
def test_too_few_days_to_expiry_takes_the_next_one(
    value: int, rule: ExpiryRule, day: date, expiry: date
) -> None:
    now = moment(day, 10, 0)
    built = resolver(Market(bar_end=now), next_below=value)
    found = order(built.resolve(intent(expiry=rule), now))
    assert found.instrument_id == option(expiry, "24950", OptionType.CE)


def test_an_expiry_the_calendar_cannot_give_is_rejected() -> None:
    assert "expiry" in reason(resolver().resolve(intent(expiry=date(2026, 1, 7)), NOW))


# --- Strikes ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("spot", "steps", "strike"),
    [
        ("25000", 0, "24950"),
        ("25000", 1, "25100"),
        ("25000", 2, "25300"),
        ("25000", -1, "24900"),
        ("25000", -2, "24800"),
        ("25080", 0, "25100"),
        ("24925", 0, "24900"),  # a tie goes to the lower strike
        ("25025", 0, "24950"),
    ],
)
def test_atm_and_offsets_step_through_the_listed_strikes(
    spot: str, steps: int, strike: str
) -> None:
    found = order(resolver(Market(spot)).resolve(intent(AtmOffset(steps)), NOW))
    assert found.instrument_id == option(date(2026, 1, 6), strike, OptionType.CE)


@pytest.mark.parametrize("steps", [3, -3])
def test_a_step_off_the_end_of_the_list_is_rejected(steps: int) -> None:
    assert "outside" in reason(resolver().resolve(intent(AtmOffset(steps)), NOW))


def test_an_absolute_strike_must_be_listed() -> None:
    built = resolver()
    found = order(built.resolve(intent(AbsoluteStrike(Decimal(25300)), opt=OptionType.PE), NOW))
    assert found.instrument_id == option(date(2026, 1, 6), "25300", OptionType.PE)
    assert "not listed" in reason(built.resolve(intent(AbsoluteStrike(Decimal(25200))), NOW))


def test_a_strike_listed_on_one_side_only_is_not_a_candidate_for_the_other() -> None:
    missing = option(date(2026, 1, 6), "24950", OptionType.CE)
    found = order(resolver(skip=[missing]).resolve(intent(), NOW))
    # 24900 and 25100 are then as near as each other, and the lower one is taken.
    assert found.instrument_id == option(date(2026, 1, 6), "24900", OptionType.CE)
    put = order(resolver(skip=[missing]).resolve(intent(opt=OptionType.PE), NOW))
    assert put.instrument_id == option(date(2026, 1, 6), "24950", OptionType.PE)


def test_an_expiry_with_no_listed_contract_is_rejected() -> None:
    now = moment(date(2026, 5, 4), 10, 0)
    assert reason(resolver(Market(bar_end=now)).resolve(intent(), now))


# --- Spot -------------------------------------------------------------------------------


def test_the_latest_tick_is_the_spot_when_there_is_one() -> None:
    market = Market("24800", tick=("25100", NOW - timedelta(seconds=3)))
    found = order(resolver(market).resolve(intent(), NOW))
    assert found.spot_at_resolution == Decimal(25100)


@pytest.mark.parametrize(
    ("age", "stale"), [(0, False), (120, False), (121, True), (86_400, True)]
)
def test_a_spot_older_than_the_limit_is_rejected(age: int, stale: bool) -> None:
    for market in (
        Market(bar_end=NOW - timedelta(seconds=age)),
        Market(None, tick=("25000", NOW - timedelta(seconds=age))),
    ):
        found = resolver(market).resolve(intent(), NOW)
        if stale:
            assert "stale" in reason(found)
        else:
            order(found)


def test_no_spot_is_rejected() -> None:
    assert "no spot" in reason(resolver(Market(None)).resolve(intent(), NOW))


def test_an_underlying_with_no_spot_instrument_is_rejected() -> None:
    assert "spot instrument" in reason(
        resolver().resolve(intent(underlying="BANKNIFTY"), NOW)
    )


def test_only_options_are_resolved() -> None:
    assert "option" in reason(resolver().resolve(intent(kind=InstrumentKind.FUT), NOW))


# --- A bar replay -----------------------------------------------------------------------


FIRST_BAR = moment(MON, 9, 16)


def bars_from(*strikes: str, at: datetime = FIRST_BAR) -> dict[InstrumentId, datetime]:
    return {option(date(2026, 1, 6), s, OptionType.CE): at for s in strikes}


def test_a_bar_replay_never_picks_a_strike_whose_first_bar_closes_after_now() -> None:
    first = bars_from("24900", "25100")
    later = option(date(2026, 1, 6), "24950", OptionType.CE)
    first[later] = moment(MON, 10, 1)
    found = order(traded(first).resolve(intent(), NOW))
    assert found.instrument_id == option(date(2026, 1, 6), "24900", OptionType.CE)
    # Closed exactly now, it counts.
    first[later] = NOW
    assert order(traded(first).resolve(intent(), NOW)).instrument_id == later


def test_a_bar_replay_steps_through_the_strikes_that_have_traded() -> None:
    found = order(traded(bars_from("24800", "24950", "25300")).resolve(intent(AtmOffset(1)), NOW))
    assert found.instrument_id == option(date(2026, 1, 6), "25300", OptionType.CE)


def test_a_bar_of_an_earlier_day_does_not_make_a_candidate() -> None:
    first = bars_from("24950", at=moment(date(2026, 1, 2), 9, 16))
    assert reason(traded(first).resolve(intent(), NOW))


@pytest.mark.parametrize(("spot", "skipped"), [("25000", False), ("25001", True)])
def test_a_bar_replay_skips_an_atm_farther_than_100_points(spot: str, skipped: bool) -> None:
    built = traded(bars_from("24900"), Market(spot))
    found = built.resolve(intent(), NOW)
    if skipped:
        assert "100 points" in reason(found)
    else:
        order(found)


def test_a_bar_replay_refuses_a_premium_target() -> None:
    rule = PremiumTarget(Decimal(100), Decimal(5))
    assert "bar replay" in reason(traded(bars_from("24950")).resolve(intent(rule), NOW))


# --- Premium and delta targets ----------------------------------------------------------


def quoted(**mids: str) -> Market:
    return Market(
        mids={
            option(date(2026, 1, 6), name.removeprefix("k"), OptionType.CE): value
            for name, value in mids.items()
        }
    )


def test_a_premium_target_takes_the_closest_mid() -> None:
    market = quoted(k24800="210", k24950="120", k25100="92", k25300="40")
    rule = PremiumTarget(Decimal(100), Decimal(10))
    found = order(resolver(market).resolve(intent(rule), NOW))
    assert found.instrument_id == option(date(2026, 1, 6), "25100", OptionType.CE)
    assert found.matched_value == Decimal(92)


def test_a_premium_tie_goes_to_the_lower_strike() -> None:
    market = quoted(k24950="105", k25100="95")
    rule = PremiumTarget(Decimal(100), Decimal(5))
    found = order(resolver(market).resolve(intent(rule), NOW))
    assert found.instrument_id == option(date(2026, 1, 6), "24950", OptionType.CE)


def test_a_premium_outside_the_tolerance_or_with_no_quote_is_rejected() -> None:
    rule = PremiumTarget(Decimal(100), Decimal(5))
    assert "tolerance" in reason(resolver(quoted(k24950="106")).resolve(intent(rule), NOW))
    assert "quote" in reason(resolver(quoted()).resolve(intent(rule), NOW))


def test_a_delta_target_is_refused() -> None:
    rule = DeltaTarget(Decimal("0.5"), Decimal("0.1"))
    assert "DeltaTarget" in reason(resolver().resolve(intent(rule), NOW))


# --- Lot size ---------------------------------------------------------------------------


def test_a_fixed_lot_policy_replaces_the_lot_of_the_records() -> None:
    built = resolver(fixed_lots={"NIFTY": 50})
    entry = order(built.resolve(intent(), NOW))
    assert (entry.lot_size, entry.quantity) == (50, 100)
    held = order(built.resolve(exit_of(entry.instrument_id), NOW))
    assert (held.lot_size, held.quantity) == (50, 100)


def test_an_underlying_missing_from_the_lot_policy_is_rejected_and_never_mixed() -> None:
    built = resolver(fixed_lots={"BANKNIFTY": 30})
    assert "lot" in reason(built.resolve(intent(), NOW))


# --- Exits ------------------------------------------------------------------------------


def test_an_exit_keeps_the_held_id_and_needs_no_spot() -> None:
    held = option(date(2026, 1, 20), "25300", OptionType.PE)
    asked = exit_of(held)
    found = order(resolver(Market(None)).resolve(asked, NOW))
    assert found.instrument_id == held
    assert (found.lot_size, found.quantity) == (LOT, 2 * LOT)
    assert found.client_tag == order_tag(asked.intent_id)
    assert found.spot_at_resolution is None and found.matched_value is None


def test_an_exit_of_an_unknown_or_expired_contract_is_rejected() -> None:
    built = resolver()
    assert reason(built.resolve(exit_of(InstrumentId("NFO:MADEUP:CE")), NOW))
    expired = option(date(2026, 1, 6), "25300", OptionType.PE)
    assert reason(built.resolve(exit_of(expired), moment(date(2026, 1, 7), 10, 0)))


def test_a_fixed_lot_policy_does_not_resolve_an_expired_contract() -> None:
    built = resolver(fixed_lots={"NIFTY": 50})
    expired = option(date(2026, 1, 6), "25300", OptionType.PE)
    assert order(built.resolve(exit_of(expired), NOW)).lot_size == 50
    assert "expired" in reason(built.resolve(exit_of(expired), moment(date(2026, 1, 7), 10, 0)))
