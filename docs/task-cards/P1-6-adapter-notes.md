# P1-6: Adapter notes for the first broker

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Suggested order: 3 of 7.
(Listed sixth in the plan; P1-2 and P1-5 need it first.)

Goal: the broker behaviour that code relies on is written down, with its source.

## Blocked by

| Open decision | Blocks this card? |
|---|---|
| First broker | **Yes.** |
| Second broker | No. |
| Historical data source | **Partly.** If the broker's history API is the source, its limits belong here (needed by phase 2, not phase 1). |
| Audit of the 2021 to 2026 option data | No. |

Read first: CLAUDE.md ("Do not guess broker API behaviour"), docs/design-spec.md sections 5.3,
5.4 and 5.18.

Files to create or change (proposed):
- docs/adapter-notes/<broker>.md
- docs/README.md (index row)
- `.gitleaks.toml` and tests/test_secret_scanning.py, only for the custom rules below. The file must
  extend gitleaks' default rules, not replace them. Test it with made-up values only.

Do not change: source code under src/.

Requirements:
- Login flow, token lifetime and expiry time, second factor, read-only credentials.
- Instrument dump: how to get it, whether it needs a session, columns, units, publish time,
  segments (NFO, BFO), whether tokens are reused.
- Rate limits and connection caps.
- Terms on automated login and on storing data.
- If Zerodha is a broker: once its real key and token formats are verified, record them with their
  source, and add custom gitleaks rules for them (P0-8). Do not guess formats.
- Every statement has a source and a date, or is marked "not verified".
- No secrets, account numbers or unredacted responses.

Acceptance:
- The owner has checked each item against the broker's documentation (review, no tests).
- For each custom gitleaks rule added, a made-up value in the verified format fails the scan.

Done when: the owner approves the notes.
