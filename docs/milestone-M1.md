# Milestone M1 checklist (Phase 1)

**M1 is met** (owner and architect, 1 January 2027). The tag `m1` is on 2ab6fb1, the commit the
owner chose. This is a snapshot: after a later push, check the Actions page instead of this file.

M1 (implementation plan): "token to canonical ID to token round-trips for equities, the index and
NIFTY options; the daily refresh runs; login and token refresh work with the first broker using a
data-only code path."

As amended:
- "Data-only code path" stands in place of "read-only credentials" (decision 46). No read-only
  Zerodha credential was found.
- The daily refresh is not "unattended" (decision 49). The owner runs the login command each
  morning, and that command is the refresh (decision 54).

## What CI has and has not run

The workflow (`.github/workflows/ci.yml`) runs ruff (`src`, `tests`), mypy (`src`) and pytest on
Ubuntu with Python 3.11 and 3.12, and on Windows with Python 3.12, plus a secret scan, on every
push. Results were read from GitHub's public API on 31 December and 1 January. Job logs were not read, so the
number of tests CI ran is not confirmed.

| Commit | What it is | CI |
|---|---|---|
| bf6cd5b | P1-1 tables and storage | passed |
| 3364a87 | P1-5 network design; a later head than P1-3 and P1-9 | passed |
| fc13d4e | P1-5 session manager and transport | passed |
| 1a9d2fa | login command, step A | passed |
| 5e28234 | snapshot step of the login command; includes efb3aa7 (P1-2) | passed |
| 090baa5 | review changes to P1-2 and P1-10 | passed |
| 70f3bcf | snapshot by default, `--keep-raw`, missing critical index | passed, all four jobs |
| 5c40bb2 | id-parsing test (e8abac6); this document | passed |
| a6abeca | head with P1-4 (4c09962 to 4ba6c50) and its documents | passed |
| 2ab6fb1 | P1-4 follow-up; tagged `m1` | passed, all four jobs |

Commits without a run of their own were pushed together with a later one that passed.

Not run by CI: anything with the real broker, a real dump or real credentials.

Locally, on Windows with Python 3.12, for 2ab6fb1: 1256 tests passed with the gitleaks binary,
ruff and mypy clean.

## M1 acceptance items

| Item | Status | Commit or card | How it is checked |
|---|---|---|---|
| Token to canonical ID to token round-trips for equities, the index and NIFTY options | **done** | P1-1 (bf6cd5b, 7297252), P1-3 (6ceb363), P1-2 (efb3aa7) | CI: `test_instrument_master.py::test_token_to_id_to_token_round_trips` (made-up records: equity, index, future, CE, PE). Real data, once, offline, 31 December: the saved dumps were parsed, saved to a temporary database and loaded. All 67,190 round-tripped: 23,340 equities, 230 indices, 699 futures, 1,675 NIFTY options and 41,246 other options. That run is not a repeatable test |
| The daily refresh runs (owner runs the login command) | **done** | P1-10 (1a9d2fa, 5e28234, 090baa5, 70f3bcf) | CI: `test_login_tool.py::test_the_full_run`, `test_refresh.py`. Owner's real run: 67,190 instruments saved, none rejected. That run used `--snapshot`, before the snapshot became the default (70f3bcf) |
| Login works with the first broker | **done** | P1-5 (fc13d4e), P1-10 | CI: `test_sessions.py::test_zerodha_exchanges_the_request_token_once` and the full-run test, on a fake HTTPS connection. Owner's real login |
| Token refresh works | **done** | P1-5, P1-10 | Zerodha has no automated renewal here: a token ends at 6 AM the next day, and the next morning's login is the refresh. Owner's second-day run, 1 January (below). The session manager's renewal logic is tested on a fake provider only (`test_renewal_before_expiry`) |
| Data-only code path | **done** | P1-5 (fc13d4e), 1f7d220 | CI: `test_architecture.py::test_the_market_data_path_cannot_place_orders`; `test_transport.py::test_every_order_path_is_refused`, `test_anything_else_is_refused`; `test_profiles.py::test_record_and_paper_take_data_but_refuse_trading_credentials`, `test_backtest_refuses_any_credential_set` |
| No start on a stale or unchecked instrument list (P1-4 without scheduling; added by the owner, 31 December) | **done**, approved 31 December without scheduling (decision 57) | 4c09962, 1197eb7, ba84fae, 4ba6c50, 2ab6fb1 | CI: `test_profiles.py`, `test_engine.py`, `test_checks.py`, `test_login_tool.py`, `test_instrument_changes.py`. Expiry check on the saved real dumps, once, offline: 733 expiries, none flagged; 15 outside the calendar, 696 with no rule, 21 against unverified data |

The data-only guarantee is about this code. The `DATA_` key itself is still treated as one that
can place orders.

## Phase 1 tasks

| Task | Status | Commit | How it is checked |
|---|---|---|---|
| P1-1 tables and storage | done, approved | bf6cd5b, 7297252 | `test_storage.py` |
| P1-2 Zerodha dump loader | done, approved | efb3aa7, 090baa5, 70f3bcf | `test_loader_zerodha.py`; real dumps parsed offline, none rejected |
| P1-3 canonical IDs and chain queries | done, approved | 6ceb363, 3fba5c7 | `test_instrument_master.py`; `test_architecture.py::test_no_code_splits_or_parses_an_id` (e8abac6) |
| P1-4 sanity checks and refusal to start (scheduling not now) | done, approved without scheduling | 4c09962, 1197eb7, ba84fae, 4ba6c50, 2ab6fb1 | See below |
| P1-5 session manager and transport | done, approved | fc13d4e | `test_sessions.py`, `test_transport.py` |
| P1-6 adapter notes | done, approved | e6ba3ed | owner's review; unverified statements are marked in the notes |
| P1-7 cross-broker matching | **deferred** | none | See below |
| P1-8 calendar covers 60 days | done, approved | c5c0d70 | `test_profiles.py::test_coverage_of_59_days_is_refused_naming_file_and_date`, `test_engine.py::test_paper_and_live_refuse_a_calendar_that_is_running_out` |
| P1-9 fixed lot size policy | done, approved | f92dc7e | `test_profiles.py::test_every_other_profile_refuses_a_fixed_lot_size_policy` |
| P1-10 login command (added) | done, approved | 1a9d2fa, 5e28234, 090baa5, 70f3bcf | `test_login_tool.py`, `test_refresh.py`; owner's real runs |

### P1-4: built except scheduling

Paper, record and live refuse to start on a trading day without that day's snapshot; the login
command checks expiries, names skipped days and alerts when it saves nothing; a read-only tool
shows the day's changes. Limits are in the card. Scheduling waits for permission to automate the
login, a decision on keeping the token, and hosting. The plan asks for it; the M1 sentence does
not.

### P1-7: deferred

It needs a second broker to be chosen and a saved dump from it (decision 33). Until then there is
no standby mapping and no cross-check of lot sizes between brokers. M1 does not ask for it.

## Not done, or carried forward

- Nothing loads instruments at startup yet: the engine checks the snapshot's date, then still
  refuses paper, record and live as not implemented (P0-7).
- Alerts only reach the log file: there is no notifier yet.
- Decision 32 (c): a rejected session must not block the event loop. **Before feeds are wired.**
- Only the 2027 calendar, NSE sessions and the NIFTY rule, is checked (decision 31). 2028 files are
  needed before 2 November 2027.
- The terms risk on storing Zerodha data is accepted, not resolved (decision 51).
- Custom secret-scan rules for Zerodha wait for verified key and token formats.

## Second-day run (1 January 2027)

As reported by the owner. The figures were not recomputed for this document.

Login and refresh worked: the snapshot was saved, 65,125 instruments, session expiry 2027-01-02
06:00 IST. This is the token refresh check, and the first real run with the snapshot as the
default.

The day's diff reconciles:

| | Instruments |
|---|---|
| First snapshot | 67,190 |
| Gone, expired | - 1,704 |
| Gone, not expired | - 1,932 |
| New | + 1,571 |
| Second snapshot | 65,125 |

- Lot size changes: 0. Token changes: 0.
- The first snapshot still returns 67,190, so the later save did not change it.
- 260 SENSEX far-dated strikes were trimmed (ten half-yearly expiries, 48 strikes down to 22).
  Probably the exchange narrowing the far-expiry band. **Not verified.** No effect on the weekly
  strategy.
- `NSE:INDIA VIX` was renamed to `NSE:INDIAVIX` by our own link change, not by the broker.
- 615 tick size changes, none in NIFTY, BANKNIFTY or SENSEX. The reason is not in the data.

## Tag

`m1` ("M1: Phase 1 complete, CI green") is an annotated tag on 2ab6fb1, the commit the owner chose.
It is pushed, and CI passed on that commit.
