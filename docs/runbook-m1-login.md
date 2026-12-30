# Runbook: M1 real login (run by the owner)

Status: DRAFT, 30 December 2026. **The login code does not exist yet** (P1-5), so only the first
section can be done now. Decision 37.

Agents never use live credentials. You run this yourself, and you never paste a key, secret, token,
password or one-time code into a chat, an issue, a file in this repository or a screenshot.

## 1. Sample instrument dumps (needed by P1-2)

1. Download Zerodha's instrument list the way Zerodha's own documentation describes. How, and
   whether it needs a login, is not verified yet (P1-6).
2. Redact it: remove anything that identifies you or your account, including any key or token in a
   file name, URL or header. Keep the column header row and the values of the instrument columns.
3. Include rows for the NIFTY 50 and SENSEX indexes, an equity, a NIFTY future, a NIFTY CE and PE,
   and SENSEX (BFO) derivatives if the file has them.
4. Put it in `data/samples/zerodha/`. `/data/` is ignored by git. It does not become a test fixture
   until Zerodha's terms on storing it have been checked.

## 2. Environment variables

Names only. Set the values in your own session or in the operating system's secret store, never in
a file in the repository. The names follow decision 28. Which values Kite Connect needs is not
verified: P1-6 and P1-5 confirm or change this list.

| Name | Holds | Used for M1 |
|---|---|---|
| `DATA_ZERODHA_API_KEY` | the API key of the app | yes |
| `DATA_ZERODHA_API_SECRET` | the API secret of the app | yes |
| `TRADING_ZERODHA_...` | trading credentials | **no, do not set** |

In PowerShell, this sets a value for the current window without it appearing on screen or in the
command history:

```
$s = Read-Host "DATA_ZERODHA_API_SECRET" -AsSecureString
$env:DATA_ZERODHA_API_SECRET = [System.Net.NetworkCredential]::new("", $s).Password
```

**Read-only credentials are not verified.** If Zerodha does not issue them, the `DATA_` key can
also place orders, and the separation is by name only (decision 28). Check this before the first
real login.

## 3. Login (after P1-5)

P1-5 adds the command and these steps: how to start the login, what Zerodha asks you to do by hand,
how to see that the session is valid, how renewal is checked, and how to clear the variables
afterwards.

## 4. What to report back

The result (worked or failed), the session state shown, the expiry time, and the error type if it
failed. Never the token, and never a full request or response.
