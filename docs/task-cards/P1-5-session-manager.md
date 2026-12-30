# P1-5: Session manager and the first broker's session provider

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Suggested order: 5 of 7.
Needs: P1-6.

Goal: the first broker is logged in at startup and daily, and its token never leaks.

## Blocked by

| Open decision | Blocks this card? |
|---|---|
| First broker | **Yes.** Login flow, token lifetime and second factor are the broker's. The base class alone could be built without it. |
| Second broker | No. |
| Historical data source | No. |
| Audit of the 2021 to 2026 option data | No. |

Also needed before approval:
- Whether the broker issues separate **read-only credentials** (not verified). M1 asks for them.
  Without them, separating by secret name is in name only (decision 28).
- Whether the broker's terms allow automated login.
- **Hosting and secrets store.** Environment variables exist today (decision 12).
- Who verifies the real login. **Agents never use live credentials**, so the owner runs that part
  of M1; the tests use a fake broker.

Read first: CLAUDE.md, docs/design-spec.md section 5.18, docs/decisions.md (9, 12, 21, 28, 29),
the P1-6 adapter notes.

Files to create or change (proposed):
- src/trading/sessions/manager.py, src/trading/sessions/<broker>.py
- src/trading/storage/ (audit log)
- tests/test_sessions.py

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
