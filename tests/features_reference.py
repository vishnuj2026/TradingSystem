"""The four indicators worked a second way, for checking `features/library` (decision 85).

It imports nothing from `trading`. It works in exact fractions over whole lists, so it shares no
rounding and no state handling with the library. A bar is (high, low, close). None means the value
is not defined yet.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from fractions import Fraction

HLC = tuple[Decimal, Decimal, Decimal]
Line = list[Fraction | None]


def _mean(values: Sequence[Fraction]) -> Fraction:
    return sum(values, Fraction(0)) / len(values)


def sma(bars: Sequence[HLC], n: int) -> Line:
    closes = [Fraction(c) for _, _, c in bars]
    return [_mean(closes[i - n + 1 : i + 1]) if i >= n - 1 else None for i in range(len(bars))]


def ema(bars: Sequence[HLC], n: int) -> Line:
    closes = [Fraction(c) for _, _, c in bars]
    line: Line = [None] * len(bars)
    if len(bars) >= n:
        value = _mean(closes[:n])
        line[n - 1] = value
        weight = Fraction(2, n + 1)
        for i in range(n, len(bars)):
            value = weight * closes[i] + (1 - weight) * value
            line[i] = value
    return line


def atr(bars: Sequence[HLC], n: int) -> Line:
    ranges: list[Fraction] = []
    for i, (high, low, _) in enumerate(bars):
        top, bottom = Fraction(high), Fraction(low)
        if i:  # the previous close stretches the range, across any break too
            before = Fraction(bars[i - 1][2])
            top, bottom = max(top, before), min(bottom, before)
        ranges.append(top - bottom)
    line: Line = [None] * len(bars)
    if len(bars) >= n:
        value = _mean(ranges[:n])
        line[n - 1] = value
        for i in range(n, len(bars)):
            value += (ranges[i] - value) / n
            line[i] = value
    return line


def supertrend(
    bars: Sequence[HLC], period: int, multiplier: Decimal
) -> list[tuple[Fraction, int, bool] | None]:
    """(value, trend, flipped) per bar."""
    out: list[tuple[Fraction, int, bool] | None] = []
    upper = lower = Fraction(0)
    trend = 0  # not started
    for i, (bar, width) in enumerate(zip(bars, atr(bars, period), strict=True)):
        if width is None:
            out.append(None)
            continue
        high, low, close = (Fraction(x) for x in bar)
        middle = (high + low) / 2
        reach = Fraction(multiplier) * width
        flipped = False
        if not trend:
            upper, lower = middle + reach, middle - reach
            trend = 1 if close > middle else -1
        else:
            before = Fraction(bars[i - 1][2])
            upper = middle + reach if before > upper else min(upper, middle + reach)
            lower = middle - reach if before < lower else max(lower, middle - reach)
            turns = close < lower if trend == 1 else close > upper
            if turns:
                trend, flipped = -trend, True
        out.append((lower if trend == 1 else upper, trend, flipped))
    return out
