# P4-1: Strategy base class, context and loader

Status: **DRAFT**, not approved and not complete. Written early, on 1 January 2027, to hold the rule
below (decision 71). The rest is drafted before Phase 4 starts.
Needs: Phase 3.

Scope: see P4-1 in docs/implementation-plan.md and design spec 5.7.

## A missing bar (decision 71)

The hub drops every bar that overlaps a time the process was down. **So after a restart a strategy
sees a missing bar, and must decide what to do about it.**

- Default: stay flat until N bars have re-formed, on every timeframe the strategy reads. N is a
  strategy parameter; its value is not chosen.
- A feed outage while the process is up leaves the same kind of hole and needs the same answer
  (P6). The hub does not yet detect or drop bars for such an outage.
- "Stay flat" means no new entries. What happens to a position already held is not decided, and
  affects order handling: **human review**.

## How a strategy sees it (proposed, card P3-4; **not approved**)

- A strategy is not sent anything for a missing bar, and `Context` has no calendar to find the hole
  with. The feature engine finds it and gives every feature output `bars_since_gap` (an int, 0 on
  the first bar after a hole). No contract change.
- `on_bar`: no entry while `bars_since_gap` < N on any series the strategy reads.
- A flip inside the hole shows, if at all, on the first bar after it. A strategy holding a position
  must compare `trend` with what it holds, not wait for `flipped`.
- A strategy that reads no feature gets no such flag. None is planned.

## Open

- What happens to a held position after a hole. Proposed: exits stay allowed, since they reduce
  exposure; entries wait. **Human review.**
- The value of N.
- Whether the `bars_since_gap` output is enough, or `FeatureEvent` and `on_bar` should carry it
  (a contract change).
