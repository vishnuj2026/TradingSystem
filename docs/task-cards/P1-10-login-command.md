# P1-10: The owner's daily login command

Status: approved with changes (owner, 30 December 2026; decision 54). Two steps. **Step A is
implemented**: steps 1 to 6 and 8 below. **Step B** (step 7) is implemented behind `--snapshot`;
without the flag the command still does step A, until the owner approves the change.
Needs: P1-5 (done), P1-1 (done), P1-3 (done); Step B needs P1-2.

Goal: the owner runs one command each morning that logs in, checks the session, saves the day's
instrument snapshot and logs out, without the token ever leaving the process's memory.

Read first: CLAUDE.md, docs/design-spec.md 5.3 and 5.18, docs/decisions.md (28, 35, 46, 49, 53),
docs/adapter-notes/zerodha.md (login), docs/runbook-m1-login.md.

Files, Step A:
- src/trading/tools/login.py
- src/trading/sessions/manager.py (`SessionError.failure`: the type name of the cause)
- src/trading/sessions/transport.py (`ResponseTooLarge`, so the limit can be told from a failed
  call when only type names are printed)
- tests/test_login_tool.py, tests/test_sessions.py, tests/test_architecture.py (one case)
- docs/runbook-m1-login.md

Files, Step B, in addition: src/trading/instruments/refresh.py (parse and save, shared with P1-4),
src/trading/storage/sqlite.py (`listed_count`, which the drop guard needs; not on the
`InstrumentStore` contract), tests/test_refresh.py, tests/test_storage.py.

Do not change: contract files.

## The command

`.venv\Scripts\python.exe -m trading.tools.login`, with `DATA_ZERODHA_API_KEY` and
`DATA_ZERODHA_API_SECRET` in the environment. One process does everything, in this order:

1. Refuse to start if a variable is missing, if any `TRADING_` variable is set, or if the input
   cannot be hidden (no real terminal).
2. Show `https://kite.zerodha.com/connect/login?v=3&api_key=<key>`. It does not open a browser.
   This line shows the API key (not the secret): question 3.
3. Read the redirect URL, or the request token alone, with a hidden prompt (`getpass`).
4. Take the request token from it in memory.
5. Log in (`BrokerSessions.login`), then run the profile check (`ensure_valid`).
6. Download the instrument dump of NSE, BSE, NFO and BFO (`MarketDataTransport.instruments`).
7. **Step B** (`--snapshot`). Parse all four (P1-2) and save one snapshot to the reference
   database. Today's raw files do not stop the run. On success it prints the snapshot id and the
   number of instruments, and writes no raw file. If the refresh is refused or fails, it writes
   the raw files as step A does (same names, never overwriting) and says so.
8. Log out.

## Requirements

- **No argument, option or environment variable takes the URL or the token.** The only arguments
  are `--snapshot [--reference-db PATH]`; anything else is refused without being echoed.
- The URL and the token are never printed, logged or put in an exception. A `GetPassWarning`
  (getpass about to echo) is an error, raised before anything is read.
- Parsing: a value with `://` is a URL and must have exactly one non-empty `request_token` in its
  query. Otherwise it is taken as the token and may hold no space, `?`, `&`, `=` or `/`. Over
  4096 characters is refused. No token format is guessed.
- Printed: the login page address, the prompt, and lines of state, expiry time (IST) and error
  type (the class name only); with `--snapshot`, also the success line or what became of the raw
  files. Nothing else; no traceback. Exit code 0 only if every step worked.
- Log records go to a file under data/logs/ through `configure_logging`, not to the console.
- The token is held in memory only and is not written to disk. Persisting a token for a
  long-running recorder is a later decision.
- **Step A** saves each dump as received to
  data/samples/zerodha/instruments-<exchange>-<date, IST>.csv (.csv.gz if the bytes are gzip).
  git ignores /data/. An existing file for the day is never overwritten: the command refuses
  before the prompt. All four are saved, or none. No parsing and no snapshot.
- Data role only (`CredentialRole.DATA`).
- One login attempt: a request token works once, so the manager is built with `max_attempts=1`.
- Once logged in, logout runs however the steps end, Ctrl+C included. A failed logout is shown by
  its error type; the session may then live until 6 AM.
- **All or nothing:** if any of the four downloads (Step B: or parses) fails, nothing is saved.
  `save` takes everything listed that day, so a partial set would record the rest as gone.
- **Step B guards**, before saving: refuse if any of the four exchanges parses to zero rows, or if
  the total count drops more than 20% against the latest snapshot. The 20% is a named constant.
- Time comes from the injected `Clock` (`RealClock` in the command). The bus is dispatched on the
  loop thread.
- Logins and logouts go to the audit log (data/sessions/audit.jsonl).
- Step B: database path `--reference-db` (only after `--snapshot`), default
  `StorageConfig.reference_db`, relative to the repository.
- `tools` may import any module: tests/test_architecture.py already allows the imports this needs
  (checked 30 December 2026). The mode and system-time rules still apply to it.

## Acceptance tests (no network, temporary folder)

The terminal, the clock and the HTTPS connection are fakes. The real transport, session manager
and Zerodha provider run.

Step A (tests/test_login_tool.py):
- The full run: the calls happen in the order above, four files are saved unchanged, exit 0.
- A redirect URL and a bare token both work.
- A URL with no token, two tokens or an empty one, and an over-long input, fail before any call.
- A missing variable, a `TRADING_` variable, an extra argument, no terminal, today's files already
  present or a `GetPassWarning` fails before the prompt (the last: before anything is read).
- A failed exchange shows the failure's type and saves nothing.
- A failed profile check, download or write: nothing saved, logout still called, non-zero exit.
- Ctrl+C during a download still logs out. A failed logout is reported.
- The fake key, secret, request token, access token and redirect URL appear in no output, log
  file, audit record, saved dump or file name. The key appears only in the login page line.

Step B:
- One snapshot is saved by a full run; a failed parse or save leaves the earlier one unchanged.
- An exchange with zero rows, or a total more than 20% lower, is refused and nothing is saved.

Done when: pytest, ruff and mypy are clean. **Human review:** the whole tool (credentials, login).

A limit of the secret tests: with a fake broker they show that the command adds no secret to what
it saves. They cannot show what the real broker puts in a dump.

## Owner's answers (30 December 2026)

1. Two steps, A before P1-2.
2. This command is the daily refresh run by hand; Step B adds the guards above.
3. The API key may appear on screen, in the login page line only.
4. The runbook recommends a local redirect address, marked as not verified.

## Making --snapshot the default (not approved yet)

The owner approves it after their first real `--snapshot` run. From then on the plain command
saves a snapshot, and raw files are written only with `--keep-raw` (and after a refused or failed
refresh).
