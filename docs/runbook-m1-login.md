# Runbook: M1 real login (run by the owner)

Status: DRAFT, 31 December 2026. The login command (P1-10) has run against the real broker, both
saving raw files and saving a snapshot (your run: 67,190 instruments, none rejected). The snapshot
is now the default. Decisions 37, 46, 54, 55 and 56.

**Calendar deadline:** calendar files covering 2028 must be added before **2 November 2027**. After
that, paper and live refuse to start: the calendar no longer covers 60 days ahead (P1-8, built).

**Stale list:** on a trading day, paper, record and live refuse to start unless the latest snapshot
was taken that day at or after 08:30 IST (P1-4, decision 57). None of the three can start yet.

Agents never use live credentials. You run this yourself, and you never paste a key, secret, token,
password or one-time code into a chat, an issue, a file in this repository or a screenshot.

## 1. Sample instrument dumps

The command of section 3, run with `--keep-raw`, saves them to `data/samples/zerodha/`, one file
per exchange, as received.
`/data/` is ignored by git. They stay private and are never committed; test fixtures are made-up
rows in the same format (decision 51).

Before you share anything from them:

1. Look for anything that identifies you or your account. None is expected, which is not verified.
2. Keep the column header row and a few rows: the NIFTY 50 and SENSEX indexes, an equity, a NIFTY
   future, a NIFTY CE and PE, and SENSEX (BFO) derivatives.
3. Compare the lot sizes for NIFTY and SENSEX derivatives with 65 and 20, the fixed values for
   historical backtests (decision 43), and report any difference.

## 2. A separate window and the environment variables

**Open a PowerShell window yourself, for this only. Never use a window in which Claude Code (or
another agent) runs, and do not start one from it:** a program inherits the environment of the
window that starts it, so it would have your credentials.

Set the values there with the hidden prompt below, never in a file in the repository. Set no
`TRADING_` variable. The names follow decision 28.

| Name | Holds | Used for M1 |
|---|---|---|
| `DATA_ZERODHA_API_KEY` | the API key of the app | yes |
| `DATA_ZERODHA_API_SECRET` | the API secret of the app | yes |
| `TRADING_ZERODHA_...` | trading credentials | **no, do not set** |

This sets both values for this window without them appearing on screen or in the command history:

```
foreach ($name in "DATA_ZERODHA_API_KEY", "DATA_ZERODHA_API_SECRET") {
    $s = Read-Host $name -AsSecureString
    Set-Item "Env:$name" ([System.Net.NetworkCredential]::new("", $s).Password)
}
```

**Assume there is no read-only credential** until Zerodha's documentation shows one (decision 46):
treat the `DATA_` key as one that can place orders. Log in by hand; do not script the login.

## 3. Daily login

**Run it after 08:30 IST, when Zerodha publishes the day's dump, and once per day.**

**Redirect address (set once, in your Kite Connect app).** A local address such as
`http://127.0.0.1/` is recommended, so that no other site receives the request token. Not verified:
whether Zerodha accepts a local address. With nothing listening there the browser shows an error
page, and the address bar still holds the address to copy.

In the window of section 2, from the repository folder:

```
.venv\Scripts\python.exe -m trading.tools.login
```

1. The command shows the login page address. It contains your API key, so do not screenshot or
   share it.
2. Open the address in your browser and log in with your own second factor.
3. The browser is redirected. Copy the whole address from the address bar.
4. Paste it at the hidden prompt. Nothing appears while you paste; press Enter. Do not give it to
   anything else and do not type it as part of a command. It lasts only a few minutes and works
   once. Your browser history keeps the address.
5. The command logs in, checks the session, downloads the four instrument dumps, saves one
   snapshot and logs out.
6. **Close the window.**

The snapshot goes to `data/reference/instruments.sqlite` (`--reference-db PATH` for another file).
On success the command prints `snapshot saved:` with the snapshot id and the number of
instruments, and writes no raw file.

Then it reports on the saved list. These lines change nothing: the snapshot is kept and the
master's dates are used.

- `expiry check:` and `not checked:` count the expiries that are off the calendar rule or not on a
  trading day, and say how many could not be checked. Flagged ones are named on further lines.
  Tell me about any. Only the 2027 NSE and NIFTY calendar data is verified.
- `skipped trading days since the last snapshot` names the days that have no list of their own.
- `not done` or `not checked (...)` means the check itself could not run, for the reason in
  brackets.

A warning or a failed run also raises an alert. **For now an alert only reaches the log file**
(`data/logs/`): read the command's output.

To see what changed since the last day with a snapshot (no credentials, any window):

```
.venv\Scripts\python.exe -m trading.tools.instrument_changes
```

**Raw files** are written to `data/samples/zerodha/` only:

- with `--keep-raw`, after the snapshot is saved; or
- when the snapshot is refused or fails, so that the problem can be looked at. The line then starts
  with `no snapshot:`.

A file that is already there is never overwritten, and the command says so (`today's raw dumps are
already there, nothing was written`). Those files are private: do not commit or paste them. The
former `--snapshot` flag no longer exists and is refused.

Besides the lines above it prints only the login page line, the prompt, the state, the expiry time
and, on failure, the error type:

| Error | Meaning |
|---|---|
| `MissingVariable`, `TradingVariableSet`, `NotATerminal`, `ExtraArgument` | fix the window or the command; nothing was sent |
| `BadRedirectInput` | the pasted text holds no single request token; nothing was sent |
| `LoginFailed (...)` | log in again with a new redirect |
| `ResponseTooLarge` | a safety limit, not necessarily a fault: it is raised only after looking at the real size. Report it |
| `TransportError`, `RateLimited` | the call failed; a failed download saves nothing |
| `LoadError` | a dump or the index link file cannot be used, over 0.1% of the rows or any row of NIFTY, BANKNIFTY or SENSEX was rejected, or NIFTY 50, NIFTY BANK or SENSEX is not in the dump; no snapshot |
| `EmptyExchange` | one of the four exchanges gave no instrument; no snapshot |
| `CountDropped` | over 20% fewer instruments than in the last snapshot; no snapshot |
| `StorageError` | the reference database cannot be read or written; no snapshot |

If it reports that logout failed, or you closed the window before it finished, end the session with
"logout from all devices" in Kite web (what the documentation calls a master logout); otherwise it
lasts until 6 AM the next day.

## 4. What to report back

The result (worked or failed), the session state shown, the expiry time, the `snapshot saved:`
line, the report lines after it, and the error type if it failed. Never the token, and never a full request or response.
