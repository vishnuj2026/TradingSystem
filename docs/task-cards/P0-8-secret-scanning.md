# P0-8: Secret scanning in CI

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Needs: P0-1.

Goal: a committed secret fails the build.

Read first: CLAUDE.md (safety rules), .github/workflows/ci.yml.

Tool (decided by the owner, 30 December 2026): the gitleaks binary, run directly. Do not use the
gitleaks GitHub Action (commercial licence).

Pin:
- Version 8.30.1 (tag `v8.30.1`, commit `83d9cd684c87d95d656c1458ef04895a7f1cbd8e`).
- File `gitleaks_8.30.1_linux_x64.tar.gz` from the GitHub release.
- SHA-256 `551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb`

Verified on 30 December 2026:
- The licence is MIT (the repository's LICENSE file).
- The SHA-256 above: the file was downloaded and hashed, and matches the line in the release's
  `gitleaks_8.30.1_checksums.txt`. It was not run.
- The release is dated 21 March 2026. GitHub reports it as not immutable, so its files could be
  replaced: keep the checksum in the workflow and never read it from the release at run time.
- In the v8.30.1 source (sources/git.go), `gitleaks git` with no `--log-opts` runs
  `git log -p -U0 --full-history --all`.
- The README lists `--redact`, `--exit-code` (default 1), `gitleaks:allow` and `.gitleaksignore`.
- The project says it is feature complete (security patches only); the author moved to
  Betterleaks.

Not verified:
- Who built the binary: the checksum comes from the same release as the file, so it detects a
  later change, not a bad release. No signature was checked.
- Whether this repository's history passes. The logging tests contain made-up secret-shaped
  strings that may be reported.
- Whether the default `git log -p` misses a secret added only while resolving a merge.
- Which key formats the default rules catch, including Indian broker tokens.
- Betterleaks was not checked at all.

Files to create or change:
- .github/workflows/ci.yml
- `.gitleaksignore`, only if needed.

Requirements:
- A separate job on push and pull request, with read-only permissions.
- Scans the full history on every run: checkout with `fetch-depth: 0`, then
  `gitleaks git --redact --no-banner .` with no `--log-opts`.
- The version and SHA-256 are written in the workflow; the job fails before unpacking if the
  checksum differs.
- Findings are redacted in the log: the log must not repeat the secret.
- No allow-list entry without a comment saying why.

Acceptance tests (must pass):
- The current repository passes.
- A branch with a made-up key in the provider's format fails. Never use a real one; delete the
  branch afterwards.

Out of scope: pre-commit hooks, GitHub's own secret scanning settings.

If a real secret is ever found: rotate it first. Removing it from history is not enough.

Sources:
- https://github.com/gitleaks/gitleaks (LICENSE, README, sources/git.go at v8.30.1)
- https://github.com/gitleaks/gitleaks/releases/tag/v8.30.1
- https://github.com/gitleaks/gitleaks-action (the licence that rules it out)
