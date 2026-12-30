# P1-10: The owner's daily login command

Status: DRAFT, 30 December 2026. Not approved. Do not implement.
Needs: P1-5 (done), P1-1 (done), P1-3 (done), **P1-2 (draft, not built)**.

Goal: the owner runs one command each morning that logs in, checks the session, saves the day's
instrument snapshot and logs out, without the token ever leaving the process's memory.

## Blocked by

| Item | State |
|---|---|
| P1-2, the dump parser | Not built. Without it the dump cannot be turned into records, so no snapshot can be saved. P1-2 waits for the owner's sample dump. See question 1. |
| Real login | Run by the owner (decision 37). Tests use fakes. |

Read first: CLAUDE.md, docs/design-spec.md 5.3 and 5.18, docs/decisions.md (28, 35, 46, 49, 53),
docs/adapter-notes/zerodha.md (login), docs/runbook-m1-login.md.

Files to create or change:
- src/trading/tools/login.py
- src/trading/instruments/refresh.py (download, parse, save; shared with P1-4)
- src/trading/sessions/manager.py (`LoginFailed` names the type of the last failure)
- tests/test_login_tool.py, tests/test_sessions.py, tests/test_architecture.py (one case)
- docs/runbook-m1-login.md (section 3)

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
7. Parse all four (P1-2) and save one snapshot to the reference database.
8. Log out.

## Requirements

- **No argument, option or environment variable takes the URL or the token.** Any extra argument
  is refused without being echoed.
- The URL and the token are never printed, logged or put in an exception. A `GetPassWarning`
  (getpass about to echo) is an error, raised before anything is read.
- Parsing: a value with `://` is a URL and must have exactly one non-empty `request_token` in its
  query. Otherwise it is taken as the token and may hold no space, `?`, `&`, `=` or `/`. Over
  4096 characters is refused. No token format is guessed.
- Printed: the login page address, the prompt, and lines of state, expiry time (IST) and error
  type (the class name only). Nothing else; no traceback. Exit code 0 only if every step worked.
- Log records go to a file under data/logs/ through `configure_logging`, not to the console.
- The token is held in memory only. It is not written to disk, and the dump is not written to
  disk either. Persisting a token for a long-running recorder is a later decision.
- Data role only (`CredentialRole.DATA`).
- One login attempt: a request token works once, so the manager is built with `max_attempts=1`.
- Once logged in, logout runs however the steps end, Ctrl+C included. A failed logout is shown by
  its error type; the session may then live until 6 AM.
- **All or nothing:** if any of the four downloads or parses fails, nothing is saved. `save` takes
  everything listed that day, so a partial set would record the rest as gone.
- Time comes from the injected `Clock` (`RealClock` in the command). The bus is dispatched on the
  loop thread.
- Logins and logouts go to the audit log (data/sessions/audit.jsonl).
- Database path: `--reference-db`, default the value of `StorageConfig.reference_db`.
- `tools` may import any module: tests/test_architecture.py already allows the imports this needs
  (checked 30 December 2026). The mode and system-time rules still apply to it.

## Acceptance tests (fake broker, fake transport, fake clock and prompt; no network, temp folder)

The fake broker stands in for the session calls and the fake transport for `MarketDataTransport`.

- The full run: the calls happen in the order above, one snapshot is saved, logout happens, exit 0.
- A redirect URL and a bare token both work.
- A URL with no token, two tokens or an empty one, and an over-long input, fail before any call.
- A missing variable, a `TRADING_` variable, an extra argument or a `GetPassWarning` fails before
  the prompt.
- A failed exchange shows the failure's type (for example `TransportError`), saves nothing.
- A failed profile check, download, parse or save: nothing saved, logout still called, error type
  shown, non-zero exit.
- One of the four downloads fails: the earlier snapshot is unchanged.
- Ctrl+C during the download still logs out.
- A failed logout is reported.
- The fake key, secret, request token, access token and redirect URL appear in no output, log
  file, audit record, database, exception or `repr`. The key appears only in the login page line.
- No file written by a run contains the access token.
- Architecture test: the imports of tools/login.py are allowed.

Done when: pytest, ruff and mypy are clean. **Human review:** the whole tool (credentials, login).

## Questions for the owner

1. **Order.** P1-2 needs your sample dump, and this command is the easiest way to get one. Proposed:
   build it in two steps. Step A: steps 1 to 6 and 8, saving the raw dump to data/samples/zerodha/
   (private, never committed) instead of parsing it. Step B, after P1-2: step 7, and stop writing
   the dump file. Step A writes the dump to disk, which the requirements above do not.
2. **Checks before saving.** Decision 35 says only the daily refresh writes the reference database.
   Proposed: this command is that refresh, run by hand, and P1-4 adds its checks to
   instruments/refresh.py. Until P1-4, a snapshot is saved with only the parser's checks.
3. **The API key on screen.** The login page address contains it, so it stays in the terminal's
   scrollback. Accept, or should the command copy the address somewhere instead of showing it?
4. **The browser.** Its history will keep the redirect URL. The token works once and only for a few
   minutes. Use a redirect URL that you control, so that no other site receives it.
