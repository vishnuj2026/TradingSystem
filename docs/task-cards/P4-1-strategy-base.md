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

## Open

- How a strategy learns that a bar is missing: nothing in the contracts says so today. It may need
  a contract change.
