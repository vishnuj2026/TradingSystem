# P1-6: Adapter notes for Zerodha (Kite Connect)

Status: APPROVED to implement, 30 December 2026 (decision 50). First of the three.

Goal: the broker behaviour that code relies on is written down, with its source and date, or marked
"not verified".

## Blocked by

| Item | State |
|---|---|
| First broker | Decided: Zerodha, Kite Connect (decision 33). |
| Approval of this card | Given (decision 50). |

Read first: CLAUDE.md ("Do not guess broker API behaviour"), docs/design-spec.md sections 5.3,
5.4 and 5.18.

Files to create or change (proposed):
- docs/adapter-notes/zerodha.md
- docs/README.md (index row)
- `.gitleaks.toml` and tests/test_secret_scanning.py, only for the custom rules below. The file must
  extend gitleaks' default rules, not replace them. Test it with made-up values only.

Do not change: source code under src/.

Requirements:
- Login flow, token lifetime and expiry time, second factor, read-only credentials.
- Instrument dump: how to get it, whether it needs a session, columns, units, publish time,
  segments (NFO, BFO), whether tokens are reused.
- Rate limits and connection caps.
- What the Kite Connect plan includes, and whether that includes historical data: 1-minute NIFTY
  spot and India VIX, how far back, and the limits per request (decision 34).
- Plan features, rate limits and historical-data inclusion are marked unverified until read from
  Zerodha's own documentation. Forum posts and other sites do not count (decision 33).
- Terms on automated login and on storing data. Automating the login waits for this.
- Whether a read-only credential exists. Until shown otherwise, assume none (decision 46).
- Every call of the API and client library that places, changes or cancels an order, for the
  P1-5 architecture test.
- The allowed data endpoints (method and path), from Zerodha's own documentation, and the calls
  that log in: the list for the P1-5 network module (decision 48).
- Once Zerodha's real key and token formats are verified, record them with their
  source, and add custom gitleaks rules for them (P0-8). Do not guess formats.
- Every statement has a source and a date, or is marked "not verified".
- No secrets, account numbers or unredacted responses.

Acceptance:
- The owner has checked each item against the broker's documentation (review, no tests).
- For each custom gitleaks rule added, a made-up value in the verified format fails the scan.

Done when: the owner approves the notes.
