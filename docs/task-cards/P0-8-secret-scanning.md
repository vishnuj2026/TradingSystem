# P0-8: Secret scanning in CI

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Needs: P0-1.

Goal: a committed secret fails the build.

Read first: CLAUDE.md (safety rules), .github/workflows/ci.yml.

Tool choice (owner to decide). Checked on 30 December 2026 from each project's own pages.

| | gitleaks CLI | gitleaks-action | detect-secrets |
|---|---|---|---|
| Licence | MIT | Commercial EULA since v2.0.0 | Apache-2.0 |
| Key | None | Organisation accounts need one; personal accounts do not | None |
| State | v8.30.1. Feature complete: security patches only; author moved to Betterleaks | v3 is current | v1.5.0 (release year not confirmed) |

- The gitleaks-action EULA describes paid tiers, while its README calls the organisation key free.
  The price was not found.
- Betterleaks (the gitleaks successor) was not checked: neither its licence nor its maturity.
- Recommendation: run the gitleaks CLI directly, not the Action, at a pinned version with a
  checksum check. It needs no key and can scan git history. Revisit Betterleaks later.
- Alternative: detect-secrets, a Python package run against a committed baseline file. It checks
  the current files, not the history.

Files to create or change:
- .github/workflows/ci.yml
- A scanner config or baseline file, only if needed.

Requirements:
- A separate job on push and pull request, with read-only permissions.
- Scans the full history once (checkout with `fetch-depth: 0`), if the tool supports it.
- The scanner version is pinned and the download is verified.
- Findings are redacted in the log: the log must not repeat the secret.
- No allow-list entry without a comment saying why.

Acceptance tests (must pass):
- The current repository passes.
- A branch with a made-up key in the provider's format fails. Never use a real one; delete the
  branch afterwards.

Out of scope: pre-commit hooks, GitHub's own secret scanning settings.

If a real secret is ever found: rotate it first. Removing it from history is not enough.

Sources:
- https://github.com/gitleaks/gitleaks
- https://github.com/gitleaks/gitleaks-action
- https://github.com/Yelp/detect-secrets
