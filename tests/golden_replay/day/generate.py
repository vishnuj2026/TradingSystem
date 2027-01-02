"""Writes the made-up day of the golden replay. It is no market data of any broker or exchange.

    .venv\\Scripts\\python.exe -m tests.golden_replay.day.generate

Running it rewrites ticks.csv and expected_bars.csv. The test fails if ticks.csv is not what this
file writes. Only random.random() is used, whose sequence Python keeps the same between versions.
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from tests.golden_replay.day import reference

from trading.core.clock import EXCHANGE_TZ
from trading.core.types import BrokerName, OptionType, cash_id, option_id

SEED = 20270104
SOURCE = BrokerName(reference.SOURCE)
DAY = date(2027, 1, 4)
_EXPIRY = date(2027, 1, 5)  # made up, like everything here
SPOT = cash_id("NSE", "NIFTY50")
_OPTIONS = (
    option_id("NFO", "NIFTY", _EXPIRY, Decimal("26000"), OptionType.CE),
    option_id("NFO", "NIFTY", _EXPIRY, Decimal("26000"), OptionType.PE),
    option_id("NFO", "NIFTY", _EXPIRY, Decimal("26100"), OptionType.CE),
)
INSTRUMENTS = (SPOT, *_OPTIONS)

# Planted prices, each far from the random ones, so that the test can find where it went.
ON_BOUNDARY = "26500.00"  # stamped 10:15:00.000 exactly
WITHIN_GRACE = "25000.00"  # stamped 10:29:59.800, arrives 10:30:00.300
LEFT_OUT = "30000.00"  # late or outside the session: in no bar

_OPEN = datetime(2027, 1, 4, 9, 15, tzinfo=EXCHANGE_TZ)
_CLOSE = _OPEN.replace(hour=15, minute=30)
_QUIET = _OPEN.replace(hour=11, minute=0)  # no instrument ticks for this minute
_MS = timedelta(milliseconds=1)
_STEP = Decimal("0.05")
_CLEAR = timedelta(seconds=2)  # no random tick of an instrument this near its planted ones


def _clock(hour: int, minute: int, second: int = 0, ms: int = 0) -> datetime:
    return datetime(2027, 1, 4, hour, minute, second, ms * 1000, tzinfo=EXCHANGE_TZ)


# instrument, stamped, arrives, price
_PLANTED = (
    (SPOT, _clock(9, 7), _clock(9, 7, 0, 200), LEFT_OUT),  # before the open
    (SPOT, _clock(10, 15), _clock(10, 15, 0, 120), ON_BOUNDARY),
    (SPOT, _clock(10, 29, 59, 800), _clock(10, 30, 0, 300), WITHIN_GRACE),
    (SPOT, _clock(10, 58, 30), _clock(11, 0, 30), LEFT_OUT),  # late
    (SPOT, _CLOSE, _clock(15, 30, 0, 200), LEFT_OUT),  # at the close
    (_OPTIONS[0], _clock(9, 8), _clock(9, 8, 0, 300), "100.00"),  # before the open
    (SPOT, _clock(15, 40), _clock(15, 40, 0, 200), LEFT_OUT),  # after the close
)


def ticks_csv() -> bytes:
    rng = random.Random(SEED)

    def below(limit: int) -> int:
        return int(rng.random() * limit)

    rows: list[tuple[datetime, str, datetime, list[str]]] = []

    def add(
        instrument: str, ts: datetime, recv: datetime, price: str, more: list[str]
    ) -> None:
        stamped = [instrument, ts.isoformat(), recv.isoformat(), price]
        rows.append((recv, instrument, ts, stamped + more))

    for number, instrument in enumerate(INSTRUMENTS):
        spot = instrument == SPOT
        price = Decimal("26000") if spot else Decimal(100 + 20 * number)
        open_interest = 100_000 * (number + 1)
        ts = _OPEN + below(2000) * _MS
        near = [stamped for who, stamped, _, _ in _PLANTED if who == instrument]
        while ts < _CLOSE:
            price += (below(9) - 4) * _STEP
            shown = f"{price:.2f}"
            if spot:
                more = ["0", "", "", ""]
            else:
                open_interest += (below(21) - 10) * 50
                bid, ask = f"{price - _STEP:.2f}", f"{price + _STEP:.2f}"
                more = [str(50 * (1 + below(20))), str(open_interest), bid, ask]
            quiet = _QUIET <= ts < _QUIET + timedelta(minutes=1)
            if not quiet and all(abs(ts - other) > _CLEAR for other in near):
                add(instrument, ts, ts + (50 + below(350)) * _MS, shown, more)
            ts += (1500 + below(30_000 if spot else 60_000)) * _MS

    for instrument, ts, recv, price in _PLANTED:
        more = ["0", "", "", ""] if instrument == SPOT else ["50", "100000", "99.95", "100.05"]
        add(instrument, ts, recv, price, more)

    lines = [reference.MADE_UP, ",".join(reference.TICK_COLUMNS)]
    lines += [",".join(row) for *_, row in sorted(rows, key=lambda r: r[:3])]
    return ("\n".join(lines) + "\n").encode("ascii")


def main() -> None:
    folder = Path(__file__).parent
    (folder / "ticks.csv").write_bytes(ticks_csv())
    rows = reference.expected_bars(
        reference.read_ticks(folder / "ticks.csv"),
        ("1m", "5m", "15m", "1h"),
        timedelta(milliseconds=1000),
    )
    (folder / "expected_bars.csv").write_bytes(reference.bars_csv(rows))


if __name__ == "__main__":
    main()
