"""The features of the made-up day, worked out without the library or the engine (card P3-5).

The bars come from `reference.py` and the values from `tests/features_reference.py`, which works
in exact fractions. This module must not import trading.features or trading.hub. Values are
compared to eight decimals, which is where the file rounds both.

    .venv\\Scripts\\python.exe -m tests.golden_replay.day.features
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import groupby
from pathlib import Path

from tests import features_reference
from tests.golden_replay.day import reference

from trading.core.events import FeatureEvent, FeatureValue
from trading.core.types import InstrumentId, Timeframe, feature_key

TIMEFRAMES = ("1m", "5m", "15m", "1h")
SMA, EMA, ATR, TREND = "sma(3)", "ema(3)", "atr(3)", "supertrend(3,2)"
LABELS = (SMA, EMA, ATR, TREND)
WARMUPS = {SMA: 3, EMA: 15, ATR: 15, TREND: 15}  # card P3-2: n, 5n, 5n, 5p
COLUMNS = (
    "instrument_id",
    "timeframe",
    "end_ts",
    "bars_since_gap",
    "sma",
    "ema",
    "atr",
    "supertrend",
    "trend",
    "flipped",
    "ready",  # one digit each for sma, ema, atr, supertrend
)
_PLACES = Decimal("0.00000001")


def _number(value: object) -> str:
    if value is None:
        return ""
    with localcontext(prec=40):
        if isinstance(value, Fraction):
            value = Decimal(value.numerator) / Decimal(value.denominator)
        assert isinstance(value, Decimal)
        return format(value.quantize(_PLACES), "f")


def row(event: FeatureEvent) -> reference.Row:
    """What the engine published, as a line of the file."""
    bar = event.bar
    values: list[Mapping[str, FeatureValue]] = []
    ready = ""
    for label in LABELS:
        key = feature_key(InstrumentId(bar.instrument_id), Timeframe(bar.timeframe), label)
        values.append(event.values[key])
        ready += "1" if event.ready[key] else "0"
    [since] = {each["bars_since_gap"] for each in values}
    sma, ema, atr, trend = values
    return (
        bar.instrument_id,
        bar.timeframe,
        bar.end_ts.isoformat(),
        str(since),
        _number(sma["value"]),
        _number(ema["value"]),
        _number(atr["value"]),
        _number(trend["value"]),
        "" if trend["trend"] is None else str(trend["trend"]),
        "" if trend["flipped"] is None else str(int(trend["flipped"])),
        ready,
    )


def expected_features(bars: Iterable[reference.Row]) -> list[reference.Row]:
    """From the expected bars, as `reference.expected_bars` gives them."""
    ordered = sorted(bars, key=lambda r: r[:3])  # by instrument, timeframe and start
    out: list[reference.Row] = []
    for (instrument, timeframe), group in groupby(ordered, key=lambda r: r[:2]):
        series = list(group)
        columns = {name: [r[i] for r in series] for i, name in enumerate(reference.BAR_COLUMNS)}
        hlc = [
            (Decimal(h), Decimal(low), Decimal(c))
            for h, low, c in zip(columns["high"], columns["low"], columns["close"], strict=True)
        ]
        sma = features_reference.sma(hlc, 3)
        ema = features_reference.ema(hlc, 3)
        atr = features_reference.atr(hlc, 3)
        trend = features_reference.supertrend(hlc, 3, Decimal(2))
        since = 0
        for i, end in enumerate(columns["end_ts"]):
            # One session with no pause, so a bar that does not start where the last ended
            # follows a hole.
            follows = i > 0 and columns["start_ts"][i] == columns["end_ts"][i - 1]
            since = since + 1 if follows else 0
            now = trend[i]
            out.append(
                (
                    instrument,
                    timeframe,
                    end,
                    str(since),
                    _number(sma[i]),
                    _number(ema[i]),
                    _number(atr[i]),
                    _number(now[0] if now else None),
                    str(now[1]) if now else "",
                    str(int(now[2])) if now else "",
                    "".join("1" if i + 1 >= WARMUPS[label] else "0" for label in LABELS),
                )
            )
    return out


def features_csv(rows: Iterable[reference.Row]) -> bytes:
    """The rows in a fixed order, so that the order of publication does not matter here."""
    lines = [reference.MADE_UP, ",".join(COLUMNS)]
    lines += [",".join(r) for r in sorted(rows, key=lambda r: r[:3])]
    return ("\n".join(lines) + "\n").encode("ascii")


def expected_csv(folder: Path, timeframes: Sequence[str] = TIMEFRAMES) -> bytes:
    bars = reference.expected_bars(
        reference.read_ticks(folder / "ticks.csv"), timeframes, timedelta(milliseconds=1000)
    )
    return features_csv(expected_features(bars))


def main() -> None:
    folder = Path(__file__).parent
    (folder / "expected_features.csv").write_bytes(expected_csv(folder))


if __name__ == "__main__":
    main()
