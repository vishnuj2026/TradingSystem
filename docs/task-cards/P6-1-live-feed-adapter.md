# P6-1: First live feed adapter

Status: **DRAFT**, not approved and not complete. Written early, on 2 January 2027, to hold the rule
on a silent feed below. The rest is drafted before it starts; the plan pulls P6-1 forward to follow
Phase 2.
Needs: Phase 2; decision 32 (c).

Scope: see P6-1 in docs/implementation-plan.md (normalisation, reconnect, health reporting) and
design spec 5.4.

## Check against broker history (decision 91)

After recorded days exist, compare the 1m bars built from live ticks with Zerodha's 1m history for
the same day. Report counts of differences; commit no prices.

## A missing fills database is refused (owner, 2 January 2027)

A paper or live run whose fills database is not there is refused at startup, unless the owner says
it is a first run. An empty database made in its place would forget the positions, the kill switch,
the day's lockouts and the approved intents.

## A feed fault blocks entries (decision 116)

A fault of the feed calls the risk engine's `connection_fault`: no more entries, one critical
alert, no flatten.

## Before paper or live runs (decision 117)

- **A notifier that reaches the owner.** Paper and live do not start with the fake one (also
  decision 32 (a)). This blocks both.
- **A FAILED run with positions open** must not just stop. **To decide before this card is
  approved:** flatten before stopping, or keep the positions and alert loudly.
- **Half-day and Muhurat sessions** have their own safety time. Today `safety_net_time` is one
  time of day, and a session that ends before it is not closed by it.

The order-handling requirements of decision 117 are on card P7-2.

## A silent feed is a gap (owner, 2 January 2027)

A run that stops cleanly writes `_stop.jsonl`, and compaction then counts the day as heard until
that stop (decision 75). If the feed had gone silent before it, a bar that was not heard to its end
would be stored as complete.

**A live feed that goes silent must be recorded as a gap in the journal before a clean stop can be
trusted.** Until that is built, no live feed may be wired to a run that compacts its bars.

Requirements:

- Silence is detected with the injected clock, while the process is up.
- The silent time is written to the journal's gaps (`_gaps.jsonl`), so that it survives a restart.
  It starts no later than the last tick heard and ends when ticks arrive again, or at the stop.
- A clean stop during a silence writes the gap before the stop marker.
- The hub drops, and compaction leaves out, every bar that overlaps a gap, as for a time the process
  was down (decision 71).
- It raises a data gap alert (spec 5.15).

Acceptance tests (fake feed and fake clock):

- A feed that goes silent and is then stopped cleanly: the bar that was forming when it went silent
  is in neither the compacted data nor the replay of the journal.
- A silence that ends leaves a gap, and the bars after it are built.
- A restart after a silence still knows of the gap.
- A quiet instrument on a feed that is otherwise delivering is not a gap.

Blocked by:

| Item | State |
|---|---|
| How long without a tick is silence | Not chosen. Needs measurements of the real feed. |
| Heartbeats and reconnect behaviour of Zerodha's WebSocket | **Unverified**; not to be guessed. See the adapter notes. |
| A rejected session must not block the event loop (decision 32 c) | Not built; due before this card. |

**Needs human review:** this decides which bars are trusted.
