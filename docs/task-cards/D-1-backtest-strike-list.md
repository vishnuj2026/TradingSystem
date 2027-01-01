# D-1: Design: strike list and snapshot id of a historical backtest

Status: DRAFT, 1 January 2027. Not approved. A design note only: **no code** (decision 41).
Needs: A-1 for the facts about the data. It waits for A-1 (decision 65).

Goal: a written rule for what strikes a backtest of a past date can choose from, and what its
manifest records.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| What strikes the 2021 to 2026 data holds | A-1. The window "looks fixed per expiry" (not confirmed). | The choice of rule. |
| Past instrument dumps | Not available: Zerodha lists live contracts only (**unverified**, from its page). | Using snapshots for past dates. |
| The choice | **Waits on the owner.** | P5-1, P5-8. |

## Options to compare

1. Strikes present in the data folder for that expiry. Simple; a strike the exchange listed but the
   data lacks is invisible, and the window may be chosen with hindsight.
2. Strikes present with a bar up to the decision time. No hindsight; depends on liquidity.
3. A rule-built list (spacing and range). Needs spacing history, which is not held, and the spec
   says never to assume a spacing.

The manifest would record, instead of a snapshot id, the data set's identity (a hash of its file
list and sizes) and the strike rule.

## Files

- docs/decisions.md (the decision), docs/design-spec.md 8.

## Acceptance

The note states the rule, how hindsight is avoided, what the manifest records and how ATM and
premium-target selection behave when a strike has no price. The owner approves it.
