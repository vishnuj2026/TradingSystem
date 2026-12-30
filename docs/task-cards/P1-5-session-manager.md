# P1-5: Session manager and the Zerodha session provider

Status: APPROVED with changes, 30 December 2026 (decision 50). **Waits for the owner's
go-ahead. Do not implement yet.** Needs: P1-6.

Goal: the system holds a valid Zerodha session from the owner's daily login, and the token never
leaks.

## Blocked by

| Item | State |
|---|---|
| P1-6 | Needed first: login flow, token lifetime, second factor. |
| Read-only credentials | Assumed not to exist until verified (decision 46). |
| Automating the daily login | **Blocked** until Zerodha's terms are checked. The owner logs in by hand. |
| Real login | Run by the owner (decision 37, docs/runbook-m1-login.md). Tests use a fake broker. |

Read first: CLAUDE.md, docs/design-spec.md section 5.18, docs/decisions.md (9, 12, 21, 28, 29, 46, 48),
the P1-6 adapter notes.

Files to create or change (proposed):
- src/trading/sessions/manager.py, src/trading/sessions/zerodha.py
- src/trading/storage/ (audit log)
- tests/test_sessions.py
- tests/test_architecture.py
- the one network module (below), src/trading/app/profiles.py and tests/test_profiles.py
- docs/runbook-m1-login.md (the login steps, section 3)

Do not change: contract files, except the one change below.

## Contract change, for review before code

The feeds and instrument loaders may not import `sessions`, so the network module is reached through
an interface in core/interfaces.py, passed in by the composition root. Its signature is to be shown
before code. Proposed home of the module: src/trading/sessions/transport.py.

Requirements:
- A base class and one provider, implementing `SessionManager`. May import core and storage only.
- Secrets are named by role: DATA_<broker>_..., TRADING_<broker>_.... A data-role request cannot
  read a TRADING_ name. Backtest builds load no credentials. Record and paper load `DATA_` only,
  and the profile guard refuses any `TRADING_` secret in them. Paper's orders go to the simulator.
- The token is held in memory; written to disk only if the flow requires it, encrypted.
- `session()` never returns an expired session.
- Renews before expiry and on an authentication error, then calls the renewal callbacks.
- Publishes `SessionStatusChanged` and `SystemAlert`. Never imports reporting.
- If login needs a human: OPERATOR_NEEDED and an alert.
- No automated login for Zerodha (decision 46): no stored password or one-time code. When a new
  login is needed the session is OPERATOR_NEEDED. Automatic renewal is tested on the fake only.
- The `DATA_` key is handled as one that can place orders (decision 46).
- The market-data code path (feeds, hub, instruments, sessions) imports nothing that places
  orders and calls no order method: `place_order`, `modify_order`, `cancel_order`, or those of
  Zerodha's client library listed in the P1-6 notes.
- In the market-data path exactly one module may use a network library, Zerodha's client library
  included (decision 48). It allows only the method and path pairs on its list and refuses
  everything else. The list is the data endpoints in the P1-6 notes and the calls that log in; no
  order call.
- Login retries are bounded, to avoid locking the account.
- The audit log records logins, renewals and failures, with no secrets.

Acceptance tests (must pass, fake broker and fake clock):
- Login, renewal before expiry and renewal after an authentication error.
- An expired session is never returned.
- The data role cannot obtain a trading secret.
- A fake secret and token appear in no log, event, audit record, repr or exception.
- Repeated failure stops retrying and ends FAILED; a second factor gives OPERATOR_NEEDED.
- Architecture test: an order import or order call in the market-data code path fails.
- The network module refuses an order path, and any path not on its list.
- Architecture test: a direct HTTP or socket library anywhere else in the market-data path fails.
- Backtest refuses any credential set; record and paper refuse a trading one.

Done when: pytest, ruff and mypy are clean. **Human review:** credentials and login.
