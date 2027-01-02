# P3-2: SMA, EMA, ATR and Supertrend

Status: **approved (decision 84); built 2 January 2027, approved (decision 95)** (decision 93).
Needs: P3-1.

Goal: the four v1 indicators, each checked against an independent calculation. The one that
matters is Supertrend(10,3) on 5-minute NIFTY 50 spot bars.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| Which reference "matches" for M3 | **Decided (decision 85):** a calculation in `tests/` that does not import the library, a worked example, and the owner comparing flip times (not values) with their chart after the first week. | Nothing. |
| How that chart seeds its ATR and which band it compares | **Verified on 10, 14, 28 and 30 December 2026** (decision 111): Wilder, seeded with the mean of the first 10 true ranges; the same bar's final band. Other days are not checked. | Nothing on those four days. |
| The trend before the first flip (the spec does not say) | **Decided (decision 85):** on the first bar with an ATR, up if the close is above hl2, else down; `flipped` false. | Nothing. |
| A new dependency (such as TA-Lib) as the reference | Proposed: none. | Nothing. |

## Design

- `sma(n)`: mean of the last n closes. Warm-up n.
- `ema(n)`: seeded with the SMA of the first n closes, factor 2/(n+1). Warm-up 5n.
- `atr(n)`: true range uses the previous close, also across a night, a pause or a missing bar.
  Seeded with the mean of the first n true ranges, then Wilder smoothing. Warm-up 5n.
- `supertrend(p, m)`: bands and flips as in design spec 5.8. Outputs `value`, `trend` (1 or -1),
  `flipped`. Warm-up 5p, so 50 five-minute bars for (10,3), less than one session of 75.
- None of the four reads volume.

**Spot index bars have volume 0** (verified for history, decision 67; live index ticks are
**unverified**). For these four it needs nothing: volume 0 is a normal bar, never "missing" and
never "not ready". A volume-weighted indicator (VWAP) on spot NIFTY would divide by zero. None is
in v1; when one is asked for, it must be refused on an index at startup or use futures volume (no
stored futures history), which needs a flag on `Feature` (**contract change**).

## Files

- src/trading/features/library/{sma,ema,atr,supertrend}.py
- tests/test_features.py, tests/features_reference.py
- src/trading/tools/check_features.py, tests/test_check_features.py (the local check)

Read first: design spec 5.6 and 5.8.

## Acceptance tests (must pass)

- Each of the four equals the reference, value by value, on made-up bars that include a gap over
  night, a flat stretch (true range 0) and several flips.
- Incremental equals whole-series over a made-up year (M3).
- A series of zero-volume bars gives the same values as with volumes.
- Worked example for Supertrend, checked by hand, committed as numbers.
- The owner's local check over a year of stored NIFTY 50 prints counts of differences only, never
  prices. Nothing stored is committed (decision 51).

The local check, 2 January 2027: 250 regular sessions, 18,750 5m bars, 1 stored day left out, no
bar differs in any of the four (`python -m trading.tools.check_features`).

Done when: pytest, ruff and mypy are clean.
