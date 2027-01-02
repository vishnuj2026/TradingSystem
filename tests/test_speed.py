"""How fast a backtest replays: made-up 1m bars of 300 option contracts and their spot, through
the whole engine with the Supertrend strategy, the risk engine and the simulated broker. Every
price is made up and nothing stored is read.

The suite replays one session of 20 strikes. For a measurement set SPEED_DAYS to a number of
sessions of all 150 strikes (one is 112,875 bar events, so 27 are about 3 million), and run with
`-s`. The Supertrend is warm after 50 bars of 5m, so a run starts to trade in its first afternoon.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Iterator
from collections.abc import Set as AbstractSet
from datetime import date, datetime, timedelta
from datetime import time as clock_time
from decimal import Decimal
from pathlib import Path

from trading.app.engine import RunStatus, build_engine
from trading.core.calendar import load_calendar
from trading.core.clock import EXCHANGE_TZ
from trading.core.config import RunConfig
from trading.core.events import BarEvent, FillEvent
from trading.core.models import InstrumentRecord, InstrumentSnapshot, TradingSession
from trading.core.types import InstrumentId, InstrumentKind, OptionType, Timeframe

D = Decimal
ROOT = Path(__file__).parents[1]
MINUTE = Timeframe("1m")
FIRST_DAY = date(2026, 1, 5)
SPOT = InstrumentId("NSE:NIFTY50")
CENTRE, STEP = 22_000, 50
STRIKES, FEW_STRIKES = 150, 20
MINUTES = 375  # of a regular session
SWING, PERIOD = 300, 100  # the spot goes up and down by this many points, over this many minutes

Contract = tuple[InstrumentId, int, OptionType | None, date | None]  # id, strike, side, expiry
Days = list[tuple[TradingSession, list[Contract]]]  # each session and what trades in it
SPOT_CONTRACT: Contract = (SPOT, 0, None, None)


def contracts(expiry: date, strikes: int) -> list[Contract]:
    """The spot and one monthly expiry, in the order their bars are replayed."""
    found = [SPOT_CONTRACT]
    for index in range(strikes):
        strike = CENTRE + (index - strikes // 2) * STEP
        for side in OptionType:
            name = f"NFO:MADEUP:{expiry:%y%b}:{strike}:{side.name}"
            found.append((InstrumentId(name), strike, side, expiry))
    return sorted(found, key=lambda contract: contract[0])


def snapshot(listed: list[Contract], now: datetime) -> InstrumentSnapshot:
    records = []
    for instrument, strike, side, expiry in listed:
        option = side is not None
        records.append(
            InstrumentRecord(
                instrument_id=instrument,
                kind=InstrumentKind.OPT if option else InstrumentKind.IDX,
                exchange=instrument.split(":")[0], underlying="NIFTY",
                expiry=expiry, strike=D(strike) if option else None,
                opt_type=side, isin=None, lot_size=65, tick_size=D("0.05"),
                valid_from=date(2025, 1, 1), valid_to=None, brokers=(),
            )
        )
    return InstrumentSnapshot("made-up", now, tuple(records))


def sessions(count: int, strikes: int) -> Days:
    """The first `count` sessions, each with the contracts of the monthly expiry it trades."""
    calendar = load_calendar(ROOT / "config" / "calendars")
    chains: dict[date, list[Contract]] = {}
    found: Days = []
    day = FIRST_DAY
    while len(found) < count:
        session = calendar.session("NSE", day)
        if session is not None:
            expiry = calendar.next_expiry("NIFTY", "monthly_nearest", session.open)
            if expiry not in chains:
                chains[expiry] = contracts(expiry, strikes)
            found.append((session, chains[expiry]))
        day += timedelta(days=1)
    return found


def bars(days: Days) -> Iterator[tuple[datetime, BarEvent]]:
    """Made as they are asked for, in the order a replay gives them: by close, then instrument."""
    elapsed = 0
    for session, listed in days:
        for offset in range(MINUTES):
            start = session.open + timedelta(minutes=offset)
            end = start + timedelta(minutes=1)
            spot = CENTRE + round(SWING * math.sin(2 * math.pi * elapsed / PERIOD))
            elapsed += 1
            for instrument, strike, side, _ in listed:
                if side is None:
                    price = spot
                else:
                    inside = spot - strike if side is OptionType.CE else strike - spot
                    price = max(inside, 0) + 40 + elapsed % 7
                last = D(price)
                yield end, BarEvent(
                    ts=end, instrument_id=instrument, timeframe=MINUTE, open=last,
                    high=last + 2, low=last - 2, close=last, volume=1,
                    start_ts=start, end_ts=end,
                )


def config() -> RunConfig:
    return RunConfig.model_validate(
        {
            "mode": "backtest",
            "feed": {"name": "replay"},
            "calendar_dir": str(ROOT / "config" / "calendars"),
            "resolver": {
                "spot_instruments": {"NIFTY": SPOT},
                "next_expiry_below_days": 0,
                "spot_max_age_seconds": 120,
            },
            "simulator": {
                "slippage_points": {"OPT": "1"},
                "capital": "10000000",
                "freeze_quantity": {"NIFTY": 1800},
                "costs_file": str(ROOT / "config" / "costs.yaml"),
            },
            "features": {"warmup_bars": 50},  # the default, 500, is a week of 5m bars
            "risk": {  # every limit set, all of them loose, so that each check runs
                "max_order_lots": 100,
                "max_position_lots_per_strategy": 100,
                "max_position_lots": 200,
                "max_daily_loss_per_strategy": "100000000",
                "max_daily_loss": "200000000",
                "daily_loss_action": "lockout_day",
                "max_quote_age_seconds": 600,
                "max_orders_per_minute": 100,
                "trading_window": {"start": "09:15", "end": "15:30"},
                "freeze_quantity": {"NIFTY": 100000},
                "safety_net_time": "15:20",
                "flatten_on_kill": True,
            },
            "strategies": [
                {
                    "id": "supertrend-nifty",
                    "type": "supertrend",
                    "params": {
                        "instrument": SPOT, "underlying": "NIFTY", "timeframe": "5m",
                        "period": 10, "multiplier": 3, "lots": 1,
                        "expiry_rule": "monthly_nearest", "strike_rule": "ATM",
                        "trade_both_sides": True, "entry_cutoff": "14:45",
                        "exit_time": "15:15", "bars_after_gap": 2,
                    },
                }
            ],
        }
    )


def first_close(day: date) -> datetime:
    return datetime.combine(day, clock_time(9, 16), EXCHANGE_TZ)


def test_a_replay_of_many_contracts_trades_and_reports_its_speed() -> None:
    whole_days = int(os.environ.get("SPEED_DAYS", "0"))
    days = sessions(whole_days or 1, STRIKES if whole_days else FEW_STRIKES)
    listed = list(dict.fromkeys(contract for _, chain in days for contract in chain))
    total = sum(len(chain) for _, chain in days) * MINUTES

    started = time.perf_counter()
    assert sum(1 for _ in bars(days)) == total
    making = time.perf_counter() - started  # what the made-up bars alone cost

    def source(wanted: AbstractSet[InstrumentId]) -> Iterator[tuple[datetime, BarEvent]]:
        return bars(days)

    engine = build_engine(
        config(),
        source=source,
        instruments=tuple(contract[0] for contract in listed),
        instrument_data=snapshot(listed, days[0][0].open),
        # Every contract trades in the first minute, so all its strikes are candidates.
        first_bar_end=lambda _instrument, day: first_close(day),
    )
    fills: list[FillEvent] = []
    engine.bus.subscribe(FillEvent, fills.append, critical=False)

    started = time.perf_counter()
    engine.start()
    took = time.perf_counter() - started

    assert engine.status is RunStatus.FINISHED
    assert fills, "the run must trade, or the order path is not timed"
    print(
        f"\n{total:,} bar events of {len(days[0][1])} instruments a session, {len(fills)} fills: "
        f"{took:.1f} s, {total / took:,.0f} events/s "
        f"(making the bars alone: {making:.1f} s); 25,000,000 events: "
        f"{25_000_000 * took / total / 60:.0f} min"
    )
