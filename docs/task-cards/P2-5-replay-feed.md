# P2-5: ReplayFeed driving SimClock

Status: approved, 1 January 2027 (decision 62). Built 2 January 2027 (decision 80); not yet reviewed.
Needs: P2-2, P2-3, P2-4.

Goal: a stored day replays through the same pipeline, and does so identically every time.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| What drives the clock | Approved as proposed (decision 62): recorded ticks replay in arrival order, and the clock follows `recv_ts`, so late ticks and timer closes happen as they did live. Stored history has no arrival time: it follows exchange time. The clock never goes backwards. | The replay order. |
| `MarketDataStore` | P2-4 (contract review). | Reading stored data. |
| Replaying only bars (imported history) | Approved as proposed (decision 62): `ReplayFeed` yields `BarEvent`s, and the hub takes 1m bars as input and builds higher ones (spec 5.4 allows bar events). A tick-level fill simulation is not possible on such data. | P2-2 must accept 1m bars. |

## Design (proposed)

- `feeds/replay.py` implements `FeedAdapter`. It imports core and instruments only and gets the
  store and the `SimClock` from the composition root.
- Before yielding an event it advances the clock to that event's time, firing due timers first.
  This replaces the loop in app/engine.py that does so for the fake ticks.
- Events at one instant come in a fixed order (time, then instrument id, then the stored order).
- `health` is always connected. Subscriptions filter what is yielded.
- A day is read in pieces, not loaded whole.

## Files

- src/trading/feeds/replay.py
- src/trading/hub/hub.py (1m bar input)
- src/trading/app/engine.py (backtest with a replay source instead of fake ticks)
- tests/test_replay.py, tests/test_engine.py, tests/test_contracts.py
- docs/design-spec.md 5.4, 8

Read first: CLAUDE.md, docs/design-spec.md 5.2, 5.4, 8; docs/decisions.md (6, 24).
Do not change: contract files beyond P2-4's.

## Acceptance tests (must pass)

- The clock never goes backwards, and a timer due before an event runs before that event.
- **M2:** two replays of one stored day give identical bars, in identical order.
- Replaying recorded ticks gives the bars the live-style run produced, late ticks included.
- Unsubscribed instruments are not delivered.
- An empty or missing day is an error, not an empty success.

Done when: pytest, ruff and mypy are clean.
