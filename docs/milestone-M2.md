# Milestone M2 checklist (Phase 2)

**M2 is not yet declared met.** Its three checks pass locally on made-up data, and the work up to
21cb0e1 is reviewed and approved. CI has not run the commits after 73994a4. This is a snapshot of
2 January 2027.

M2 (implementation plan): "replaying a stored day twice gives identical bars; a restart from the
journal gives identical state; the importer rejects bad data in tests."

As amended:
- The golden replay day is made up, not recorded (decisions 51 and 63): broker data may not be
  committed, and there is no recorder before P6.
- A restart does not bring back the bars the outage touched. They are dropped (decisions 60 and
  71), so "identical state" means every other bar is identical and none differs (decision 81,
  confirmed by the owner, decision 82).

## What CI has and has not run

The workflow (`.github/workflows/ci.yml`) runs ruff (`src`, `tests`), mypy (`src`) and pytest on
Ubuntu with Python 3.11 and 3.12, and on Windows with Python 3.12, plus a secret scan, on every
push. Results were read from GitHub's public API on 2 January. Job logs were not read.

| Commit | What it is | CI |
|---|---|---|
| bf1a3b7 | P2-3 journal; a later head than P2-1 and P2-2 | passed, all four jobs |
| 2b17c5a | P2-4 store and compaction; after the P2-3 review changes | passed, all four jobs |
| 73994a4 | P2-6 step B store; the last pushed commit | passed, all four jobs |
| c273588 to 21cb0e1 | calendar kinds and pauses, history rule, BSE calendar, P6-1 card, P2-5, P2-7, this file | **not pushed, not run** |
| 0285926, 040f21f and later | BSE sessions verified, hub tick grace and bar delay, documents | **not pushed, not run** |

So P2-5 and P2-7 have **never run on Linux or on Python 3.11**. The M2 replay check asks for both
Windows and Linux (card P2-7); only Windows is done.

Locally, on Windows with Python 3.12, at 040f21f: 1673 tests passed with the gitleaks binary, ruff
and mypy clean.

## M2 acceptance items

| Item | Status | Commit or card | How it is checked |
|---|---|---|---|
| Replaying a stored day twice gives identical bars | **done locally** | P2-5 (9a3285c), P2-7 (4b5f390) | `golden_replay/test_day.py`: ticks of a made-up day against committed expected bars, and two replays in the same order. `test_replay.py::test_two_replays_of_a_stored_day_give_identical_bars_in_identical_order`: stored 1m bars from Parquet |
| A restart from the journal gives identical state | **done locally**, with the amendment above | P2-3 (bf1a3b7, 37ee180), P2-7 | `golden_replay/test_day.py::test_a_restart_in_the_middle_gives_the_same_bars_outside_the_outage`; `test_journal.py::test_a_restart_after_any_tick_loses_only_the_bars_around_it`, `test_the_engine_restarts_from_its_journal`, `test_a_process_killed_in_the_middle_of_a_write_is_restored` |
| The importer rejects bad data in tests | **done** (the checks of 73994a4 passed CI; the rule of 4d43e4b is local only) | P2-6 step B (b0c5d02, 31982b6, 73994a4, 4d43e4b) | `test_history_parser.py::test_bad_data_refuses_the_whole_day`, `test_one_bad_candle_takes_the_good_ones_of_its_day_with_it`; `test_history_store.py::test_refused_days_known_or_new_are_not_written` |

**Not checked:** no real stored day has been replayed. The backtest takes its days from the code
that calls it; no command or config field selects them yet (decision 80).

## Phase 2 tasks

| Task | Status | Commit | How it is checked |
|---|---|---|---|
| P2-1 bar builder | reviewed and approved by the architect | 5f08266, c273588 | `test_bar_builder.py` |
| P2-2 hub, with `on_bar` | reviewed and approved by the architect; 040f21f **for review** | b3d47b1, 9a3285c, 040f21f | `test_hub.py` |
| P2-3 journal | done, approved | bf1a3b7, 37ee180 | `test_journal.py` |
| P2-4 Parquet and compaction | done, approved | 2b17c5a, 78e4283 | `test_parquet.py`, `test_compact_eod.py` |
| P2-5 replay feed | approved | 9a3285c | `test_replay.py` |
| P2-6 step A, probe and fetch | run by the owner | a6d0cef, 43491c4, ebd8dd1 | `test_import_history.py`; the owner's real run (decision 67) |
| P2-6 step B, check and store | approved | b0c5d02, 31982b6, 73994a4, 4d43e4b | `test_history_parser.py`, `test_history_store.py` |
| P2-7 golden replay | approved | 4b5f390 | `golden_replay/test_day.py` |
| A-1 data audit | draft, not run | none | not part of M2 (decision 65) |
| D-1 backtest strike list | draft, waits for A-1 | none | not part of M2 |

Also approved: special sessions with a kind and a pause (c273588, a contract change:
`SessionKind`, and `kind`, `pause` on `TradingSession`) and the BSE special sessions (91e9585). The
P6-1 card (9da78f9) is a draft. Since the review: BSE 2021 to 2026 is marked as verified
(0285926, decision 82) and the hub keeps the tick grace apart from the bar delay (040f21f,
decision 83).

The plan also asks for at least 12 months of 1-minute NIFTY. Stored again on 2 January 2027, after
the owner deleted the old copy, with the rule of 4d43e4b:

| Instrument | Days stored | 1m bars | Refused days | Days the calendar does not explain, not also refused |
|---|---|---|---|---|
| NIFTY50 | 2,859 | 1,069,229 | 100 | 7 |
| INDIAVIX | 2,830 | 1,058,355 | 128 | 7 |
| SENSEX | 2,180 | 810,357 | 0 | 5 |

Checked on disk: 2,859 date folders, each with a manifest; every file a manifest names exists and
no other file is there; the row counts equal the bars above. Nothing under `data/` is in git.

## What the owner must do

Nothing here logs in or calls Zerodha.

1. Push when ready, and check that all four CI jobs pass. M2 should not be declared before that.
2. Decide whether M2 is met, and which commit gets the tag `m2`.

## Not done, or carried forward

- History not stored: refused days (NIFTY50 100, INDIAVIX 128) and days the calendar does not
  explain (NIFTY50 8, INDIAVIX 8, SENSEX 5; one of the 8, 2015-11-11, is also refused). Before 2021
  this includes two full Saturday sessions, 2015-02-28 and 2020-02-01, and the evening sessions.
  They stay out (decision 82).
- No calendar before 2021, so a replay of stored history before 2021 fails.
- The command line still replays the fake ticks. An instrument added during a day is delivered from
  the next day. A bar replay gives the hub no latest price (decision 80), so a backtest's fills must
  come from bar prices (draft card P5-8).
- Unverified until something is recorded live: tick timestamps and delivery, volume after a
  reconnect, and what a real day looks like. Whether Zerodha revises past candles is also open.
- Calendar: the 2026 NSE holidays, the 2024-01-22 holiday and the 2021 to 2023 Muhurat sessions
  are confirmed by the owner (the circulars for 2021 to 2023 and for 2024-01-22 were not read). The
  BSE notices are not checked (BSE holidays are copied from NSE).
- 2028 calendar files are needed before 2 November 2027.
- Decision 32 (c): a rejected session must not block the event loop. **Before feeds are wired.**
- Alerts still reach only the log file: there is no notifier.

## Tag

None yet. The owner chooses the commit after CI.
