# Runbook: history probe, fetch and store

Status: 1 January 2027. The owner ran the probe and the fetch against the real broker that day
(decision 67). Decisions 51, 55, 64, 66 to 68.

Agents never run it against Zerodha and never use live credentials. You run it yourself, and you
never paste a key, secret, token, password or one-time code into a chat, an issue, a file in this
repository or a screenshot.

It gets 1-minute candles of **NIFTY 50**, **India VIX** and **SENSEX** and saves each response as received. It
converts nothing and stores nothing else. Checking and storing the saved files is offline (sections 9
and 10).

## 1. Before you start

- A Kite Connect app with historical data.
- A snapshot in `data/reference/instruments.sqlite`, made by the login command
  ([runbook-m1-login.md](runbook-m1-login.md), section 3). The three index tokens are read from it.

## 2. A separate window and the environment variables

**Open a PowerShell window yourself, for this only. Never use a window in which Claude Code (or
another agent) runs, and do not start one from it.**

Set no `TRADING_` variable; the command refuses to start with one. This sets the two values for this
window without them appearing on screen or in the command history:

```
foreach ($name in "DATA_ZERODHA_API_KEY", "DATA_ZERODHA_API_SECRET") {
    $s = Read-Host $name -AsSecureString
    Set-Item "Env:$name" ([System.Net.NetworkCredential]::new("", $s).Password)
}
```

Treat the key as one that can place orders (decision 46). The command cannot: it uses only the
market-data module, whose endpoint allow-list has no order endpoint.

## 3. Logging in

Both commands log in as the login command does: they show the login page address (it contains your
API key, so do not share it), you log in, copy the whole redirected address and paste it at the
hidden prompt. Each run needs its own login, and a redirect address works once. Every run logs out
at the end, also after a failure or Ctrl+C.

Run from the repository folder. Any time of day works; do not run it twice at once.

## 4. The probe, first

```
.venv\Scripts\python.exe -m trading.tools.import_history probe
```

For each index it asks, in about a dozen requests:

| Line | What it answers |
|---|---|
| `last 7 days: N candles on D days, times of day A to B, ...` | can the history be had; what a candle looks like. A first time of 09:15 and a last of 15:29: the stamp is the start of the minute |
| `N days in one request: the whole range / not the whole range` | the longest range one request returns. It stops at the first that is not whole or fails |
| `N years ago: ...` | how far back the history goes |
| `largest range proven: N days` | the range the fetch will use |

"Whole range" allows up to 5 missing days at either end, for weekends and holidays. A limit of the
API may show as a failed request instead of a shorter answer; either is a result.

**What the run of 1 January 2027 showed** (NIFTY 50 and India VIX): history is available back to
2015-01-09; 375 candles a day from 09:15 to 15:29, stamped with the start of the minute; six values
per candle; index volume zero; 60 days per request worked and 90 failed with `TransportError`.

**SENSEX was added after that run** and has not been probed. Run the probe again first: a fetch with
the old `probe.json` stops with `NoProbe`. The fetch then asks only for days not yet saved, which for
NIFTY 50 and India VIX means days after the last run.

## 5. The fetch

```
.venv\Scripts\python.exe -m trading.tools.import_history fetch
```

Options: `--from 2026-01-01`, `--to 2026-12-31` (no later than yesterday), `--reference-db PATH`.

- It asks newest first, in ranges no longer than the probe proved, and saves each response.
- Without `--from` it goes back until 60 days in a row hold no candle. A longer gap inside the
  history would stop it early: run again with `--from` set to an earlier date.
- After a failed request, run the same command again. Days already saved are not asked again. This
  includes saved answers with no candle: to ask for those again, delete their files.
- One run cannot show whether Zerodha revises past candles later. That stays open.

**Warnings.** `warning: NIFTY50: the request from S to E has its first candle on F, N days after
the start` means more than 5 days at the start of that range hold no candle. A weekend with
holidays explains 5 days at most, so the answer may have been cut short, or the data has a hole.
`... has no candles` is the same for a whole range. The oldest range is not warned of: the history
begins inside it. The number is repeated at the end of each index's `candles saved` line. The files
are kept as received. To ask again for a range, delete its file and run the fetch again. Report
warnings. A fetch run again repeats them from the saved files.

## 6. The files

Under `data/history/zerodha/` (ignored by git): `probe.json`, `probe/<run>/` and
`minute/NIFTY50/`, `minute/INDIAVIX/`,
`minute/SENSEX/`. A response that was not understood is saved with the ending
`.unexpected`. A saved response is never overwritten.

**These files are private (decision 51): never commit, paste or redistribute them.**

## 7. What you will see on failure

| Error | Meaning |
|---|---|
| `BadArguments`, `NoProbe`, `IndexNotInDatabase`, `StorageError`, `MissingVariable`, `TradingVariableSet`, `NotATerminal`, `BadRedirectInput` | nothing was sent |
| `LoginFailed (...)` | log in again with a new redirect |
| `SessionRejected` | the session ended; the run stops. Run again |
| `TransportError`, `RateLimited`, `RequestRefused`, `ResponseTooLarge` | that request failed. Report it |
| `UnexpectedResponse` | the response is not what the documentation shows. Report it |

Details are in `data/logs/history-*.jsonl`.

## 8. What to report back

The printed lines from the probe (counts, dates and times of day only), the `candles saved` lines of
the fetch, and any error line. Never the login address, a token, or the content of a saved file.
Then **close the window**.

## 9. Checking the saved files

Offline, no login, writes nothing, about 2 minutes. Use any window:

    .venv\Scripts\python.exe -m trading.tools.history_parser

It prints counts, dates and times only, and exits 1 if any day is refused, a calendar session has
no candle, a file is not understood or an index has no file. A refused day is refused as a whole;
refused days are listed in runs of dates with their reasons, and for off-minute days by how far off
the timestamps are. A day is stored only if the calendar explains it (decision 69): from 2021 a
session or a listed special session, before that a weekday 09:15 to 15:30. Any other day with
candles is listed as "not stored", with its candle count and first and last time. That alone does
not fail the run.

**Known issues** (said so in the report, and not stored): SENSEX 2022-08-09 has 4 candles, 14:21
to 14:24, on a holiday.

## 10. Storing the saved files

Offline, no login, no credentials, about 9 minutes for the files of 1 January 2027:

    .venv\Scripts\python.exe -m trading.tools.import_history store

Options: `--reference-db PATH`, `--allow-shrink`. It writes every accepted day as 1-minute bars
(dataset `BROKER_HISTORY`, source `zerodha`) under `data/market/`, which git ignores. Refused days
and days the calendar does not explain are not written. Storing again replaces the same days, so it
is safe to repeat. It does not remove a day stored before that it would not write now: delete
`data/market/bars/broker_history` first for that.

It prints counts per index: days and bars written, rows replaced, days not written (known and new
refusals) and days not written because the calendar does not explain them. It exits 1 on a new
refused day, a file it does not understand, an index with no file or a failed write.

A day that would get fewer rows than it already has stops the run. Find out why before using
`--allow-shrink`. If it stops because `writer.lock` exists and no other command is writing, delete
the file named in the message.

**The stored data is private (decision 51), like the saved responses.**
