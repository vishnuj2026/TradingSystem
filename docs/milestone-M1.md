# Milestone M1 checklist (Phase 1)

As of 31 December 2026. **M1 is not yet declared met: it waits on the owner** (see the checklist at
the end). This is a snapshot: after a later push, check the Actions page instead of this file.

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
push. Results were read from GitHub's public API on 31 December. Job logs were not read, so the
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
| 4c09962 to 4ba6c50 and later | P1-4 and its documents | **not run** (not pushed) |

Commits without a run of their own were pushed together with a later one that passed.

Not run by CI: anything with the real broker, a real dump or real credentials.

Locally, on Windows with Python 3.12, at 4ba6c50: 1251 tests passed with the gitleaks binary, ruff
and mypy clean.

## M1 acceptance items

| Item | Status | Commit or card | How it is checked |
|---|---|---|---|
| Token to canonical ID to token round-trips for equities, the index and NIFTY options | **done** | P1-1 (bf6cd5b, 7297252), P1-3 (6ceb363), P1-2 (efb3aa7) | CI: `test_instrument_master.py::test_token_to_id_to_token_round_trips` (made-up records: equity, index, future, CE, PE). Real data, once, offline, 31 December: the saved dumps were parsed, saved to a temporary database and loaded. All 67,190 round-tripped: 23,340 equities, 230 indices, 699 futures, 1,675 NIFTY options and 41,246 other options. That run is not a repeatable test |
| The daily refresh runs (owner runs the login command) | **done** | P1-10 (1a9d2fa, 5e28234, 090baa5, 70f3bcf) | CI: `test_login_tool.py::test_the_full_run`, `test_refresh.py`. Owner's real run: 67,190 instruments saved, none rejected. That run used `--snapshot`, before the snapshot became the default (70f3bcf) |
| Login works with the first broker | **done** | P1-5 (fc13d4e), P1-10 | CI: `test_sessions.py::test_zerodha_exchanges_the_request_token_once` and the full-run test, on a fake HTTPS connection. Owner's real login |
| Token refresh works | **waiting on the owner** | P1-5, P1-10 | Zerodha has no automated renewal here: a token ends at 6 AM the next day, and the next morning's login is the refresh. Checked by the second day's run (checklist, item 2). The session manager's renewal logic is tested on a fake provider only (`test_renewal_before_expiry`) |
| Data-only code path | **done** | P1-5 (fc13d4e), 1f7d220 | CI: `test_architecture.py::test_the_market_data_path_cannot_place_orders`; `test_transport.py::test_every_order_path_is_refused`, `test_anything_else_is_refused`; `test_profiles.py::test_record_and_paper_take_data_but_refuse_trading_credentials`, `test_backtest_refuses_any_credential_set` |
| No start on a stale or unchecked instrument list (P1-4 without scheduling; added by the owner, 31 December) | **built; review waiting on the owner** | 4c09962, 1197eb7, ba84fae, 4ba6c50 | CI has not run these. `test_profiles.py`, `test_engine.py`, `test_checks.py`, `test_login_tool.py`, `test_instrument_changes.py`. Expiry check on the saved real dumps, once, offline: 733 expiries, none flagged; 15 outside the calendar, 696 with no rule, 21 against unverified data |

The data-only guarantee is about this code. The `DATA_` key itself is still treated as one that
can place orders.

## Phase 1 tasks

| Task | Status | Commit | How it is checked |
|---|---|---|---|
| P1-1 tables and storage | done, approved | bf6cd5b, 7297252 | `test_storage.py` |
| P1-2 Zerodha dump loader | done; **review of 70f3bcf waiting on the owner** | efb3aa7, 090baa5, 70f3bcf | `test_loader_zerodha.py`; real dumps parsed offline, none rejected |
| P1-3 canonical IDs and chain queries | done, approved | 6ceb363, 3fba5c7 | `test_instrument_master.py`; `test_architecture.py::test_no_code_splits_or_parses_an_id` (e8abac6) |
| P1-4 sanity checks and refusal to start (scheduling not now) | built; **review waiting on the owner** | 4c09962, 1197eb7, ba84fae, 4ba6c50 | See below |
| P1-5 session manager and transport | done, approved | fc13d4e | `test_sessions.py`, `test_transport.py` |
| P1-6 adapter notes | done, approved | e6ba3ed | owner's review; unverified statements are marked in the notes |
| P1-7 cross-broker matching | **deferred** | none | See below |
| P1-8 calendar covers 60 days | done, approved | c5c0d70 | `test_profiles.py::test_coverage_of_59_days_is_refused_naming_file_and_date`, `test_engine.py::test_paper_and_live_refuse_a_calendar_that_is_running_out` |
| P1-9 fixed lot size policy | done, approved | f92dc7e | `test_profiles.py::test_every_other_profile_refuses_a_fixed_lot_size_policy` |
| P1-10 login command (added) | done; **review of 70f3bcf waiting on the owner** | 1a9d2fa, 5e28234, 090baa5, 70f3bcf | `test_login_tool.py`, `test_refresh.py`; owner's real runs |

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

## Owner checklist

### 1. Review

- [ ] 70f3bcf (snapshot by default; a missing critical index fails the load). It is the human
      review of the login tool and the load rule.
- [ ] e8abac6 (the id-parsing test).
- [ ] 4c09962, 1197eb7, ba84fae, 4ba6c50 (P1-4). 4c09962 is a startup guard: human review.

### 2. Daily diff on the second day's real snapshot

- [ ] The next morning, after 08:30 IST, run the login command once, as in
      `runbook-m1-login.md` section 3. It should print `snapshot saved:`. This also checks "token
      refresh" and is the first real run with the snapshot as the default.
- [ ] Then, in any PowerShell window in the repository folder (no credentials needed), run this. It
      only reads the database and compares the latest snapshot with the last one of an earlier day.

```powershell
.venv\Scripts\python.exe -m trading.tools.instrument_changes
```

Fallback, if the tool fails: this script does the same comparison.

```powershell
@'
import collections, datetime, sqlite3
from pathlib import Path
from trading.core.clock import EXCHANGE_TZ
from trading.storage.sqlite import SqliteInstrumentStore

path = Path("data/reference/instruments.sqlite")
db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
rows = db.execute("SELECT snapshot_id, taken_at FROM snapshot ORDER BY seq").fetchall()
names = [r[0] for r in db.execute("SELECT DISTINCT underlying FROM instrument")]
db.close()

def day(taken_at):
    return datetime.datetime.fromisoformat(taken_at).astimezone(EXCHANGE_TZ).date()

new_id, new_day = rows[-1][0], day(rows[-1][1])
earlier = [r for r in rows if day(r[1]) < new_day]
if not earlier:
    raise SystemExit("only one day is saved: run this after the second day's login")
old_id, old_day = earlier[-1][0], day(earlier[-1][1])
store = SqliteInstrumentStore(path, read_only=True)

def listed(snapshot_id):
    found = {}
    for start in range(0, len(names), 500):
        for r in store.load(snapshot_id, names[start:start + 500]).records:
            if r.valid_to is None:
                found[r.instrument_id] = r
    return found

old, new = listed(old_id), listed(new_id)

def show(title, ids, source):
    kinds = collections.Counter(source[i].kind.value for i in ids)
    traded = [i for i in ids if source[i].underlying in ("NIFTY", "BANKNIFTY", "SENSEX")]
    print(f"{title}: {len(ids)} {dict(kinds)}; NIFTY, BANKNIFTY, SENSEX: {len(traded)}")
    for i in sorted(traded)[:5]:
        print("   ", i)

gone = old.keys() - new.keys()
expired = {i for i in gone if old[i].expiry and old[i].expiry < new_day}
both = old.keys() & new.keys()
print(f"{old_day}: {len(old)} listed; {new_day}: {len(new)} listed")
show("new", new.keys() - old.keys(), new)
show("gone, expired", expired, old)
show("gone, not expired", gone - expired, old)
show("lot size changed", {i for i in both if old[i].lot_size != new[i].lot_size}, new)
show("tick size changed", {i for i in both if old[i].tick_size != new[i].tick_size}, new)
show("token changed", {i for i in both
     if old[i].brokers[0].broker_token != new[i].brokers[0].broker_token}, new)
'@ | .venv\Scripts\python.exe -
```

- [ ] Look at the result. Expected, though not verified against a real second day: new contracts,
      expired contracts gone, and little else. For NIFTY, BANKNIFTY and SENSEX, anything under
      "gone, not expired", "lot size changed", "tick size changed" or "token changed" needs an
      explanation before M1 is declared.
- [ ] Report back the output lines. They hold counts and a few instrument ids, no credentials.

### 3. CI on the tagged commit

- [ ] Push `main`: `git push origin main`
- [ ] On the Actions page, check that all four jobs passed for the commit you will tag:
      `git rev-parse --short HEAD`

### 4. Tag

- [ ] After items 1 to 3, with `<commit>` replaced by that hash:

```powershell
git tag -a m1 <commit> -m "M1: Phase 1 complete, CI green"
git push origin m1
```
