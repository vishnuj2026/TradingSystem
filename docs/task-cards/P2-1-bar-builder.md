# P2-1: Bar builder

Status: DRAFT, 1 January 2027. Not approved. Do not implement.
Needs: nothing new. `TickEvent` and `BarEvent` already exist in core/events.py, so the "models" half
of the plan's P2-1 is done.

Goal: ticks become 1-minute bars, and 1-minute bars become higher timeframes, the same way live and
in replay.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| Late-tick rule (design point 1) | **Waits on the owner.** | The close rule. |
| How Zerodha stamps and delivers ticks | **Unverified.** Whether index packets carry an exchange timestamp, whether the stream sends every trade or samples, how cumulative volume behaves. The binary byte order is not stated in Zerodha's page. | Nothing here (input is `TickEvent`); P6-1, and the value of the late-tick grace. |
| Agreement with the broker's official bars | **Unverified** (Zerodha): bars built from ticks may differ from its candles. | Nothing; checked later on real data. |

## Design (proposed)

- `hub/bar_builder.py` imports core only. It is a plain object: ticks or a timer go in, closed bars
  come out. It does not publish and has no clock of its own.
- Bars align to the session open from the calendar (09:15 on a normal day), not to the wall clock,
  so a special session aligns to its own open. The last bar of a session may be short (1h:
  15:15 to 15:30).
- A bar holds ticks with start <= ts < end. `ts` of the bar equals `end_ts`.
- No tick in a minute means no bar. Nothing is forward-filled. A higher bar is built from the 1m
  bars that exist, and there is none if there are none.
- Ticks before the open or at or after the close make no bar. Index prints after the close are
  expected to be left out (**unverified** Zerodha and exchange behaviour).
- Volume is the sum of `volume_delta`, in units. Open interest, bid and ask are the last seen.
- A tick without a positive price, or out of session, is counted, not built and never logged one
  by one.

1. **Late tick** (exchange time inside a bar that is already closed). Proposed: the closed bar is
   never changed or republished; the tick is left out of bars, still journaled, and counted. The
   boundary timer waits a grace period (a config value) after the boundary. Its value needs
   measured lag, which does not exist yet.

## Files

- src/trading/hub/bar_builder.py
- tests/test_bar_builder.py

Read first: CLAUDE.md, docs/design-spec.md 4.2, 5.2, 5.5; docs/decisions.md ("Data decisions").
Do not change: contract files.

## Acceptance tests (must pass)

- 1m bars from made-up ticks have the exact open, high, low, close, volume, OI, bid and ask.
- A tick exactly on a boundary belongs to the next bar.
- A bar closes on the first tick at or after the boundary, or on the timer call, and only once.
- 5m, 15m and 1h bars equal those computed independently from the 1m bars, from a 09:15 open.
- A short last bar, a later special-session open, a minute with no tick, and a whole empty 5m slot.
- Out-of-session and late ticks change no bar and are counted.
- The same ticks give the same bars twice.
- The builder keeps a bounded amount of state.

Done when: pytest, ruff and mypy are clean.
