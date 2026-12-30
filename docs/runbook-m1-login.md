# Runbook: M1 real login (run by the owner)

Status: DRAFT, 30 December 2026. **There is no login command yet** (see section 3), so only the first
section can be done now. Decisions 37 and 46.

**Calendar deadline:** calendar files covering 2028 must be added before **2 November 2027**. After
that, paper and live refuse to start (P1-8, not built yet).

Agents never use live credentials. You run this yourself, and you never paste a key, secret, token,
password or one-time code into a chat, an issue, a file in this repository or a screenshot.

## 1. Sample instrument dumps (needed by P1-2)

1. Download Zerodha's instrument list the way Zerodha's own documentation describes. How, and
   whether it needs a login, is not verified yet (P1-6).
2. Redact it: remove anything that identifies you or your account, including any key or token in a
   file name, URL or header. Keep the column header row and the values of the instrument columns.
3. Include rows for the NIFTY 50 and SENSEX indexes, an equity, a NIFTY future, a NIFTY CE and PE,
   and SENSEX (BFO) derivatives if the file has them.
4. Compare the lot sizes in the dump for NIFTY and SENSEX derivatives with 65 and 20, the fixed
   values for historical backtests (decision 43), and report any difference.
5. Put it in `data/samples/zerodha/`. `/data/` is ignored by git. It stays private and is never
   committed; test fixtures are made-up rows in the same format (decision 51).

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

**Assume there is no read-only credential** until Zerodha's documentation shows one (decision 46):
treat the `DATA_` key as one that can place orders. Log in by hand; do not script the login.

## 3. Login (not possible yet)

P1-5 built the login code but **no command that runs it**: its card listed none. Until a later card
adds one, do not attempt a real login with this program.

What the command will ask you to do by hand:

1. Open `https://kite.zerodha.com/connect/login?v=3&api_key=YOUR_KEY` in your browser and log in
   with your own second factor.
2. The browser is redirected to your app's redirect URL. Its query holds a `request_token`, which
   lasts only a few minutes. Give it to the command, and to nothing else.

The session then lasts until 6 AM the next day. There is no automatic renewal for Zerodha: repeat
the login.

## 4. What to report back

The result (worked or failed), the session state shown, the expiry time, and the error type if it
failed. Never the token, and never a full request or response.
