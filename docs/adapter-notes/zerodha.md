# Zerodha (Kite Connect) adapter notes

Card P1-6. Read on **30 December 2026** from Zerodha's own pages. Nothing here was checked against
a real account, and no request was made to the API.

Every statement carries a source tag from the table below, or says **not verified**. All sources
have the date above. "Not verified" means Zerodha's pages that were read do not say it: do not
write code that relies on it.

## Sources

| Tag | Source |
|---|---|
| D:index | https://kite.trade/docs/connect/v3/ |
| D:user | https://kite.trade/docs/connect/v3/user/ |
| D:response | https://kite.trade/docs/connect/v3/response-structure/ |
| D:errors | https://kite.trade/docs/connect/v3/exceptions/ |
| D:quotes | https://kite.trade/docs/connect/v3/market-quotes/ |
| D:history | https://kite.trade/docs/connect/v3/historical/ |
| D:ws | https://kite.trade/docs/connect/v3/websocket/ |
| D:orders | https://kite.trade/docs/connect/v3/orders/ |
| D:gtt | https://kite.trade/docs/connect/v3/gtt/ |
| D:portfolio | https://kite.trade/docs/connect/v3/portfolio/ |
| D:alerts | https://kite.trade/docs/connect/v3/alerts/ |
| D:mf | https://kite.trade/docs/connect/v3/mutual-funds/ |
| D:margins | https://kite.trade/docs/connect/v3/margins/ |
| D:changelog | https://kite.trade/docs/connect/v3/changelog/ |
| Terms | https://kite.trade/terms/ |
| Product | https://zerodha.com/products/api/ |
| Lib | https://github.com/zerodha/pykiteconnect, `master`: `kiteconnect/connect.py` and `ticker.py` (code, not documentation; the branch moves) |
| Forum | Replies by Zerodha staff on the Kite Connect forum, as reported by the owner on 2 January 2027 (not 30 December). **Not the official docs**; no link is recorded, and no page was read here |

## Read this first: two clauses in the terms

These are quotations. What they allow for this project is the **owner's question to settle with
Zerodha**; this file does not interpret them. The owner has accepted the risk and nothing waits for
the answer (decision 51).

1. Paper trading. "You are not permitted to use the APIs and/or live market data for virtual/mock
   trading apps, trading related games, to mislead or deceive others, for fraudulent or malicious
   purposes [...]" (Terms 2a). The paper profile runs a simulated broker on live market data.
2. Storing data. "Unless expressly permitted by Zerodha or by the applicable laws, you will not
   [...] do the following with content returned from the APIs. Scrape, build databases, or
   otherwise create permanent copies of such content, or keep cached copies with the intent of
   redistributing." (Terms 4b). The record profile, the history import and the reference database
   all keep copies. The instrument page separately says to "store in a database at your end"
   (D:quotes), for the instrument list.

Other terms that touch the design:

- "The APIs are not meant for placing fully automated trades (without manual intervention). If you
  wish to use the APIs for full automation, you should seek necessary approvals from the exchange."
  (Terms 2e)
- Access is only "by the means described in the documentation"; circumventing them may end access
  (Terms 2a).
- Use is "within India" (Terms 2a). Live market data may not be shown to the public (Terms 2a).
- Logs and trails are to be kept for at least 5 years, or as the law requires (Terms 5a).
- A static IP for placing orders may be registered only by retail clients who meet SEBI's
  "Tech-savvy" definition, with an undertaking (Terms 13). Whether market data needs a static IP:
  **not verified**.

## Account, login and session

| Item | What is documented | Source |
|---|---|---|
| Needed | An active Zerodha trading account with TOTP two-factor enabled; a developer app with a redirect URL | D:index |
| Credentials | `api_key` and `api_secret` | D:index |
| Login page | `https://kite.zerodha.com/connect/login?v=3&api_key=...`, opened by the user | D:user |
| Result | A `request_token` in the query of the redirect URL; "lifetime is only a few minutes" | D:user |
| Exchange | `POST /session/token` with `api_key`, `request_token`, `checksum` = SHA-256 of api_key + request_token + api_secret, giving an `access_token` | D:user |
| Request header | `Authorization: token api_key:access_token`; `X-Kite-Version: 3` | D:user, D:changelog |
| Expiry | 6 AM the next day ("regulatory requirement"), unless ended earlier by logout through the API or a master logout in Kite web | D:user |
| Early end | `TokenException` with HTTP 403: logout, natural expiry, or "the user logging into another Kite instance" | D:errors |
| Refresh token | "only available to certain approved platforms". Assume there is none | D:user |
| Logout | `DELETE /session/token` with `api_key` and `access_token` in the query | D:user |
| Response secrets | The token response also holds `access_token`, `public_token`, `enctoken`, `refresh_token` and the user's name, email and id | D:user |

- The exact second-factor steps on the login page: **not verified** (not part of the API pages).
- Terms on automating the login: no clause read names it. Terms 2a (documented means only) applies
  and the documented login is the user opening the page. Whether automation is allowed: **not
  verified**. The login stays manual (decision 49).
- Whether a second login of the same `api_key` ends the first session: **not verified** beyond the
  D:errors line above.

**Read-only credential: none found.** No page read describes a key, scope or setting that limits a
session to market data. The only "read permissions" mentioned is the refresh token for approved
platforms (D:user). Decision 46's assumption stands: a data session can place orders.

Secrets travel in URLs: the WebSocket takes `api_key` and `access_token` as query parameters
(D:ws), and so does logout (D:user). **Never log a URL**. The client library's `debug=True` logs
the headers, including the token (Lib).

## Instrument dump

| Item | What is documented | Source |
|---|---|---|
| Endpoints | `GET /instruments` (all), `GET /instruments/:exchange` | D:quotes |
| Session | The example sends the `Authorization` header, so assume a session is needed | D:quotes |
| Format | CSV, described as gzipped | D:quotes |
| Columns | `instrument_token, exchange_token, tradingsymbol, name, last_price, expiry, strike, tick_size, lot_size, instrument_type, segment, exchange` | D:quotes |
| `name` | "Name of the company (for equity instruments)"; empty on the derivative rows in the example | D:quotes |
| `expiry` | `yyyy-mm-dd`, empty for equity | D:quotes, D:response |
| `lot_size` | "Quantity of a single lot" | D:quotes |
| `tick_size` | "Value of a single price tick"; the unit is not stated (**not verified**) | D:quotes |
| `instrument_type` | `EQ`, `FUT`, `CE`, `PE` | D:quotes |
| Publication | Generated once a day; fetch "ideally at around 08:30 AM" | D:quotes |
| Unique key | `exchange` + `tradingsymbol`; "Exchanges may reuse instrument tokens for different derivative instruments after each expiry" | D:quotes |
| Expired contracts | Only live contracts are listed; expired tokens cannot be obtained | D:history |
| Exchanges | The token response example lists NSE, BSE, NFO, BFO, CDS, BCD, MCX, MF | D:user |
| Segments | The example shows `NSE`, `NFO-FUT`, `NFO-OPT`, `MCX` | D:quotes |

**Not verified, and P1-2 needs each of these from real sample rows** (runbook-m1-login.md):

- the BSE derivative `segment` values;
- how indices appear (segment, `instrument_type`, `tradingsymbol`), including NIFTY 50, SENSEX and
  India VIX;
- what `name` holds for index options;
- the time zone and exact time of publication;
- whether a contract can leave the dump before its expiry.

The dump is a mixture: the parser must not assume every row is equity or derivative.

## Market data

| Call | Limit per call | Source |
|---|---|---|
| `GET /quote?i=EXCHANGE:SYMBOL` | 500 instruments | D:quotes |
| `GET /quote/ohlc`, `GET /quote/ltp` | 1000 instruments | D:changelog |

A key with no data is left out of the quote response (D:quotes). Timestamps in JSON are IST
(D:response).

WebSocket `wss://ws.kite.trade` (D:ws):

- Up to 3000 instruments per connection and 3 connections per API key. An older changelog entry
  says 1000 (D:changelog); the WebSocket page is taken as current.
- Modes `ltp`, `quote`, `full`; subscribe by `instrument_token`.
- Binary market data, big integers in paise (divide by 100; currencies differ). Index packets have
  a different, shorter layout. A 1-byte heartbeat every couple of seconds. Text frames carry order
  updates, errors and messages.
- Byte order of the binary fields: not stated on the page (**not verified**; the library's
  `_unpack_int` is the reference).

## Request formats (for P1-5)

| Call | What is documented | Source |
|---|---|---|
| Stream URL | `wss://ws.kite.trade?api_key=xxx&access_token=xxxx` | D:ws |
| Subscribe | Text frame `{"a": "subscribe", "v": [408065, 884737]}`, tokens as numbers | D:ws |
| Unsubscribe | `a` is `unsubscribe`, `v` is a list of tokens (in a table, no example) | D:ws |
| Mode | `{"a": "mode", "v": ["full", [408065]]}` | D:ws |
| Token exchange | The example is `curl -d` with header `X-Kite-Version: 3`. A form body follows from `-d`; the page does not say so | D:user |
| Token response | `{"status": "success", "data": {..., "access_token": ...}}` | D:user |
| Logout | `api_key` and `access_token` in the query, header `X-Kite-Version`; answers `"data": true` | D:user |
| Profile | `X-Kite-Version` and `Authorization` headers | D:user |
| Quote keys | `i` repeated once per instrument, `?i=NSE:INFY&i=NSE:NIFTY+50` | D:quotes |
| Candle parameters | `from`, `to` as `yyyy-mm-dd hh:mm:ss`; `continuous` and `oi` are 0 or 1; defaults when omitted are not stated | D:history |

None of these was checked with a real request. The first real login and calls are the check.

## Historical candles (decision 34)

`GET /instruments/historical/:instrument_token/:interval` with `from`, `to`
(`yyyy-mm-dd hh:mm:ss`), `continuous`, `oi`. Intervals `minute`, `3minute`, `5minute`,
`10minute`, `15minute`, `30minute`, `60minute`, `day`. A candle is timestamp (with `+0530`), open,
high, low, close, volume, and OI when asked (D:history). `continuous=1` gives day candles only, for
NFO and MCX futures (D:history).

Response shape (D:history, read 1 January 2027): `{"status": "success", "data": {"candles":
[[...], ...]}}`, each candle an array in the order above, six values, seven with `oi=1`; the
timestamp is written like `2017-12-15T09:15:00+0530` and the numbers are unquoted. The page does
**not** say that the timestamp is the start of the candle (its example from 09:15 begins with a
09:15 candle), what an empty result looks like, or anything about index instruments.

| Question | Answer |
|---|---|
| Included in the plan? | Yes, in **Connect** (Product) |
| How far back for 1-minute data? | NIFTY 50 and India VIX: to 2015-01-09, nothing 15 years back (Run) |
| Largest date range per request? | 60 days (Run) |
| 1-minute NIFTY spot and India VIX available? | Yes (Run) |

**Verified by the owner's probe and fetch, 1 January 2027** ("Run" above; NIFTY 50 and India VIX,
interval `minute`, and only this):

- The 1-minute history is available.
- It goes back to 2015-01-09. Nothing was returned 15 years back.
- A candle is stamped with the **start** of its minute: the first of a day is 09:15, the last
  15:29, 375 a day.
- A candle has six values.
- The volume of an index candle is zero.
- One request returns at most 60 days: 60 worked, 90 failed with `TransportError`. The API's own
  message for that is not known.
- Saved: 1,107,423 candles of NIFTY 50 and 1,107,036 of India VIX.

**Still not verified:** whether past candles are revised later.

## Plans and limits

Plans (Product): **Personal**, free: order, GTT and alert management, margin and portfolio
calls. **Connect**, Rs 500 a month: the full suite, with WebSocket streaming and historical
candles. Whether Personal can fetch the instrument dump or quotes: **not verified**. Plan for
Connect.

| Endpoint group | Rate limit | Source |
|---|---|---|
| Quote | 1 request/second | D:errors |
| Historical candle | 3 requests/second | D:errors |
| Order placement | 10 requests/second, 400 orders/minute, 5000 orders/day, 25 modifications per order | D:errors |
| All other | 10 requests/second | D:errors |

HTTP 429 means rate limited. Errors are JSON with `status`, `message` and `error_type` (D:errors,
D:response). Going beyond a limit needs Zerodha's written consent (Terms 2b).

## Network allow-list (decision 48, for P1-5)

Deny by default. Match method, host and the whole path; never a prefix.

Data calls, host `api.kite.trade`:

| Method | Path | Source |
|---|---|---|
| GET | `/instruments` | D:quotes |
| GET | `/instruments/{exchange}`, `{exchange}` one of `NSE`, `BSE`, `NFO`, `BFO` | D:quotes |
| GET | `/quote` | D:quotes |
| GET | `/quote/ohlc` | D:quotes |
| GET | `/quote/ltp` | D:quotes |
| GET | `/instruments/historical/{instrument_token}/{interval}`, digits and the listed intervals | D:history |

Streaming: `wss://ws.kite.trade` (D:ws). The only messages sent are `subscribe`, `unsubscribe` and
`mode`.

Session calls, host `api.kite.trade`. These are not read-only; they are listed separately:

| Method | Path | Use | Source |
|---|---|---|---|
| POST | `/session/token` | Exchange the request token | D:user |
| DELETE | `/session/token` | Log out | D:user |
| GET | `/user/profile` | Check that a session works (read-only) | D:user |

The login page on `kite.zerodha.com` is opened by the owner in a browser, not by this program.
Do not follow redirects to a host that is not listed.

## Calls that place, change or cancel (for the P1-5 architecture test)

Everything here is **refused** by the market-data path.

| Method and path | Client library method (Lib) | Source |
|---|---|---|
| POST `/orders/{variety}` | `place_order`, `place_autoslice_order` | D:orders, Lib |
| PUT `/orders/{variety}/{order_id}` | `modify_order` | D:orders |
| DELETE `/orders/{variety}/{order_id}` | `cancel_order`, `exit_order` | D:orders, Lib |
| POST `/gtt/triggers` | `place_gtt` | D:gtt |
| PUT `/gtt/triggers/{id}` | `modify_gtt` | D:gtt |
| DELETE `/gtt/triggers/{id}` | `delete_gtt` | D:gtt |
| POST `/alerts`, PUT `/alerts/{uuid}`, DELETE `/alerts` | none found in Lib | D:alerts |
| PUT `/portfolio/positions` | `convert_position` | D:portfolio |
| POST `/portfolio/holdings/authorise` | none found in Lib | D:portfolio |
| POST `/mf/orders`, DELETE `/mf/orders/{order_id}` | `place_mf_order`, `cancel_mf_order` | Lib only |
| POST `/mf/sips`, PUT and DELETE `/mf/sips/{sip_id}` | `place_mf_sip`, `modify_mf_sip`, `cancel_mf_sip` | Lib only |

An **alert of type `ato` places an order** when it triggers (D:alerts), so the alert endpoints are
order paths. The mutual fund page says order placement "can't be done" (D:mf) although the library
still has the methods.

The client library `kiteconnect` contains every method above and does its own networking. Using it
in the market-data path would bypass the allow-list.

## Orders: tag and market protection (decision 113)

Neither point is from the official docs, and neither is **verified against the current docs**.

- **Order tag** (Forum): at most 20 characters, alphanumeric. Our rule is narrower: uppercase
  letters and digits only, derived from the `intent_id` by a hash, the same in backtest and live.
- **Market protection** (Forum): market orders need market protection. A value of 0 is rejected,
  and omitting it applies no default. `OrderIntent` has no such field. The live order adapter
  (P6) must decide how it is set, and check it against the docs first.

## Secret formats and scanning

No page read states the format or length of an `api_key`, `api_secret`, `request_token` or
`access_token`. **No custom gitleaks rule was added**; formats are not guessed. Add rules when the
formats are confirmed from a documented source.
