# P1-10: The owner's daily login command

Status: implemented (decisions 54 and 56). It was built in two steps: **Step A** saved the raw
dumps, **Step B** saves a snapshot. Step B is the default since the owner's first real snapshot run
(31 December 2026); the raw files of step A are written with `--keep-raw`.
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
7. Parse all four (P1-2) and save one snapshot to the reference database, then print the snapshot
   id and the number of instruments. Raw files are written only with `--keep-raw`, or when the
   refresh is refused or fails: the same names as in step A, never overwriting, and the output says
   what happened.
8. Log out.

## Requirements

- **No argument, option or environment variable takes the URL or the token.** The only arguments
  are `[--keep-raw] [--reference-db PATH]`, in either order; anything else is refused without being
  echoed.
- The URL and the token are never printed, logged or put in an exception. A `GetPassWarning`
  (getpass about to echo) is an error, raised before anything is read.
- Parsing: a value with `://` is a URL and must have exactly one non-empty `request_token` in its
  query. Otherwise it is taken as the token and may hold no space, `?`, `&`, `=` or `/`. Over
  4096 characters is refused. No token format is guessed.
- Printed: the login page address, the prompt, and lines of state, expiry time (IST) and error
  type (the class name only), the success line and what became of the raw files. Nothing else; no
  traceback. Exit code 0 only if every step worked, the raw files included when `--keep-raw` asked
  for them. Files already there are not a failure.
- Log records go to a file under data/logs/ through `configure_logging`, not to the console.
- The token is held in memory only and is not written to disk. Persisting a token for a
  long-running recorder is a later decision.
- **Raw files:** each dump as received, in
  data/samples/zerodha/instruments-<exchange>-<date, IST>.csv (.csv.gz if the bytes are gzip).
  git ignores /data/. An existing file for the day is never overwritten; the run goes on and says
  nothing was written. All four are written, or none.
- Data role only (`CredentialRole.DATA`).
- One login attempt: a request token works once, so the manager is built with `max_attempts=1`.
- Once logged in, logout runs however the steps end, Ctrl+C included. A failed logout is shown by
  its error type; the session may then live until 6 AM.
- **All or nothing:** if any of the four downloads fails, nothing is saved. If any dump cannot be
  used, no snapshot is saved. `save` takes everything listed that day, so a partial set would record
  the rest as gone.
- **Guards**, before saving: refuse if any of the four exchanges parses to zero rows, or if
  the total count drops more than 20% against the latest snapshot. The 20% is a named constant.
- Time comes from the injected `Clock` (`RealClock` in the command). The bus is dispatched on the
  loop thread.
- Logins and logouts go to the audit log (data/sessions/audit.jsonl).
- Database path `--reference-db`, default
  `StorageConfig.reference_db`, relative to the repository.
- `tools` may import any module: tests/test_architecture.py already allows the imports this needs
  (checked 30 December 2026). The mode and system-time rules still apply to it.

## Acceptance tests (no network, temporary folder)

The terminal, the clock and the HTTPS connection are fakes. The real transport, session manager
and Zerodha provider run.

tests/test_login_tool.py:
- The full run: the calls happen in the order above, one snapshot is saved, no raw file, exit 0.
- `--keep-raw` saves four files unchanged; files already there are never overwritten.
- A redirect URL and a bare token both work.
- A URL with no token, two tokens or an empty one, and an over-long input, fail before any call.
- A missing variable, a `TRADING_` variable, an unknown argument, no terminal, no index link file
  or a `GetPassWarning` fails before the prompt (the last: before anything is read).
- A failed exchange shows the failure's type and saves nothing.
- A failed profile check or download: nothing saved, logout still called, non-zero exit.
- A refused or failed refresh leaves the earlier snapshot unchanged and keeps the raw files.
- Ctrl+C during a download still logs out. A failed logout is reported.
- The fake key, secret, request token, access token and redirect URL appear in no output, log
  file, audit record, database, saved dump or file name. The key appears only in the login page
  line.

Done when: pytest, ruff and mypy are clean. **Human review:** the whole tool (credentials, login).

A limit of the secret tests: with a fake broker they show that the command adds no secret to what
it saves. They cannot show what the real broker puts in a dump.

## Owner's answers (30 December 2026)

1. Two steps, A before P1-2.
2. This command is the daily refresh run by hand; Step B adds the guards above.
3. The API key may appear on screen, in the login page line only.
4. The runbook recommends a local redirect address, marked as not verified.

## The snapshot as default (owner, 31 December 2026)

The owner's first real `--snapshot` run saved 67,190 instruments with none rejected, so the plain
command now saves a snapshot and `--snapshot` is gone.
