# D-1: Design: strike list and data set id of a historical backtest

Status: **note written 2 January 2027; not approved.** A design note only: **no code** (decision
41). Once approved, the rule goes into `decisions.md` and design spec 8.
Needs: A-1 (done, decisions 96 to 101).

Goal: a written rule for what strikes a backtest of a past date can choose from, and what its
manifest records.

## What the data allows (from the audit)

- A strike has rows only near **each day's** spot: about 3% either side in 2021 to 2023, about 8%
  from 2024. The set moves with spot, so it is not the exchange's list.
- After a strike first appears, 19.2% of its later strike-days have no row at all.
- Within 1% of spot in the last week, under 0.2% of minutes are missing. From 1% to 5% away, 20%
  to 40% are missing, even in the last week.
- Past instrument dumps do not exist (Zerodha lists live contracts only, **unverified**), so there
  is no listed strike list for a past date.

## The choice

| | 1. Every strike with a file for the expiry | 2. Strikes with a closed bar that day by time t (**proposed**) | 3. A list built from a spacing rule |
|---|---|---|---|
| Look-ahead | **Yes:** a strike is there because spot moved to it, perhaps days later | None from later rows. One bias stays, below | None |
| List size | Wide and stable | Small at 09:15, grows through the day | As chosen |
| A chosen strike has a price | Often not | Yes, at least once today | Often not |
| Needs | Nothing | Nothing | The spacing history, which is not held; the spec says never to assume a spacing |

**Proposed rule.** At decision time t, a strike of one expiry and side is a candidate if it has a
bar that has **closed** by t on that day. Bars are stamped with their start, so this means a stamp
of t less one minute or earlier. A stamp of t would be a bar that is still forming.

**A variation to consider (2b):** also count strikes that traded on the previous trading day. It is
still without look-ahead and gives a full list at the open, but it offers strikes that may have no
price today, which are then skipped (decision 99). Not proposed: rule 2 is simpler.

**The bias that stays.** The data's makers chose which strikes to include from where spot went,
possibly over the whole day. A strike that traded early can be missing altogether because spot
later left it. No rule can bring it back. It matters for strikes away from the money, most in 2021
to 2023, and the report says so.

## When a strike has no price

"No price" here means: no closed bar by t today (for choosing), or no row at the minute a fill is
due (decision 99).

| Rule in the intent | Behaviour (proposed) | The other way, and its cost |
|---|---|---|
| `AtmOffset(0)` | The candidate nearest to spot. If it is farther from spot than a maximum in points, set in config (**value not chosen**), the entry is skipped and counted. | No maximum: a hole near the money silently trades a different contract. |
| `AtmOffset(n)` | n places through the candidates. A run counts the entries where a strike that appeared on an earlier day of the expiry lay between ATM and the chosen one without being a candidate. | Skip those entries: safer, and loses trades mainly away from the money. |
| `PremiumTarget` | **Refused at startup** in a bar replay: it needs a bid/ask mid, the data has none, and the contract says a mid is never the last traded price. | Use the last closed bar's close as a stand-in, only for candidates with a bar in the last minute, and label the run. It needs the owner's decision and a spec change. |
| `AbsoluteStrike` | Used if it is a candidate; otherwise skipped and counted. | none |
| Exit of a held contract | Never re-chosen. Decision 99: "unpriceable", closed at intrinsic value from the stored spot, counted, reported both ways, flagged above 1%. | none |

A tie between two strikes at the same distance from spot is settled by card P5-1, the same way
live and in a backtest.

## What the manifest records (instead of a snapshot id)

- `dataset_id`: SHA-256 over the sorted list of `file name` and `size in bytes` of the source zips.
  Names without folders, so that moving the folder changes nothing.
- `excluded`: the files left out (decision 98).
- `row_rules`: the version of the row rules (decision 100).
- `strike_rule`: its name and version, and the ATM maximum.
- `calendar` and `code` versions.

A list of names and sizes does not notice a file changed in place at the same size. Hashing the
contents would (about 1 GB, read once by the importer). **Suggested: hash the contents.** The
owner's wording was the list and sizes, so that is what is written above.

If the run reads the store and not the zips, the importer writes `dataset_id`, `excluded` and
`row_rules` next to what it imports, and the runner copies them (card P5-7).

## Files

- This card now; `docs/decisions.md` and design spec 8 once approved.

## Acceptance

The note states the rule, how hindsight is avoided, what the manifest records and how ATM and
premium-target selection behave when a strike has no price. The owner approves it.

## For the owner to decide

1. Rule 2, or 2b.
2. The ATM maximum distance.
3. `PremiumTarget` refused (proposed), or the close as a stand-in.
4. The manifest hash: names and sizes, or contents.
