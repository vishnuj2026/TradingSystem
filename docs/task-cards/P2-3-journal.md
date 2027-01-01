# P2-3: Journal writer and replay on restart

Status: DRAFT, 1 January 2027. Not approved. Do not implement.
Needs: P2-1, P2-2.

Goal: after a crash the hub comes back to the state it had.

## Blocked by

| Item | State | Blocks |
|---|---|---|
| Format | **Waits on the owner.** Proposed: JSON lines (no new dependency), over MessagePack. | The writer. |
| A gap while the process was down | **Waits on the owner.** Proposed: bars that overlap the gap are marked or dropped, not presented as whole. `BarEvent` has no field for "partial", so marking is a contract change; dropping needs none. Proposed: drop. | Restart behaviour. |
| Volume after a reconnect | **Unverified** (Zerodha): how cumulative volume behaves across a reconnect. The adapter computes `volume_delta`. | P6-1, not this card. |

## Design (proposed)

- `hub/journal.py` implements the existing `Journal` interface: one append-only file per day per
  feed under the run's storage folder, so one source can be deleted (decision 51). Every line
  carries the source.
- `append` only buffers. A writer task writes a batch every 100 ms or 1,000 records (spec 5.5).
  A write failure is a critical fault; the journal is a critical subscriber (decision 21).
- Lines are written in arrival order. Decimals as strings, times as UTC.
- Restart: replay the day's journal through the same hub code before strategies start. Replayed
  records are not journaled again.
- "Identical state" means: as of the last record flushed to disk. Up to one batch can be lost. A
  half-written last line is skipped and counted; a bad line anywhere else stops the start.
- Journals hold broker data: under `/data/`, never committed.

## Files

- src/trading/hub/journal.py
- src/trading/hub/hub.py (replay path)
- src/trading/app/engine.py
- tests/test_journal.py, tests/test_hub.py
- docs/design-spec.md 5.5, 5.14

Read first: CLAUDE.md, docs/design-spec.md 5.5, 5.14; docs/decisions.md (21, 51).
Do not change: contract files (`Journal` already has append, flush and replay).

## Acceptance tests (must pass; temporary folder, fake clock)

- **M2:** stop at any tick, restart from the journal: latest, recent, closed bars and the forming
  bar equal those of a run that never stopped.
- A round trip keeps every field, Decimals and time zones included.
- A half-written last line is tolerated; a corrupt middle line is refused.
- A failing write publishes a critical alert and faults the bus.
- Nothing is journaled twice after a restart.
- One source's files can be deleted and the rest still replay.

Done when: pytest, ruff and mypy are clean. **Human review:** restart behaviour, since positions
and risk will later rest on it.
