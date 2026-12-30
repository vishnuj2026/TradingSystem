# P1-5: Session manager and the Zerodha session provider

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Order: 5 of 6 (decision 39).
Needs: P1-6.

Goal: the first broker is logged in at startup and daily, and its token never leaks.

## Blocked by

| Item | State |
|---|---|
| P1-6 | Needed first: login flow, token lifetime, second factor. |
| Read-only credentials | Unverified. Without them the role separation is by name only (decision 28). |
| Zerodha's terms on automated login | Unverified (P1-6). |
| Hosting and secrets store | Open. Environment variables exist today (decision 12). |
| Real login | Run by the owner (decision 37, docs/runbook-m1-login.md). Tests use a fake broker. |

Read first: CLAUDE.md, docs/design-spec.md section 5.18, docs/decisions.md (9, 12, 21, 28, 29),
the P1-6 adapter notes.

Files to create or change (proposed):
- src/trading/sessions/manager.py, src/trading/sessions/zerodha.py
- src/trading/storage/ (audit log)
- tests/test_sessions.py
- docs/runbook-m1-login.md (the login steps, section 3)

Do not change: contract files.

Requirements:
- A base class and one provider, implementing `SessionManager`. May import core and storage only.
- Secrets are named by role: DATA_<broker>_..., TRADING_<broker>_.... A data-role request cannot
  read a TRADING_ name. Backtest, paper and record builds load no trading secrets.
- The token is held in memory; written to disk only if the flow requires it, encrypted.
- `session()` never returns an expired session.
- Renews before expiry and on an authentication error, then calls the renewal callbacks.
- Publishes `SessionStatusChanged` and `SystemAlert`. Never imports reporting.
- If login needs a human: OPERATOR_NEEDED and an alert.
- Login retries are bounded, to avoid locking the account.
- The audit log records logins, renewals and failures, with no secrets.

Acceptance tests (must pass, fake broker and fake clock):
- Login, renewal before expiry and renewal after an authentication error.
- An expired session is never returned.
- The data role cannot obtain a trading secret.
- A fake secret and token appear in no log, event, audit record, repr or exception.
- Repeated failure stops retrying and ends FAILED; a second factor gives OPERATOR_NEEDED.

Done when: pytest, ruff and mypy are clean. **Human review:** credentials and login.
