# P0-8: Secret scanning in CI

Status: approved by the owner and built, 30 December 2026. The CI job passed on `6e792f7`. The merge
commit option was added after that and has not run in CI yet. Needs: P0-1.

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
  `gitleaks_8.30.1_checksums.txt`.
- The release is dated 21 March 2026. GitHub reports it as not immutable, so its files could be
  replaced: keep the checksum in the workflow and never read it from the release at run time.
- In the v8.30.1 source (sources/git.go), `gitleaks git` with no `--log-opts` runs
  `git log -p -U0 --full-history --all`.
- The README lists `--redact`, `--exit-code` (default 1), `gitleaks:allow` and `.gitleaksignore`.
- The project says it is feature complete (security patches only); the author moved to
  Betterleaks.

Found while building (the Windows x64 binary of 8.30.1, run locally):
- This repository's history passes: 21 commits, no leaks. No `.gitleaksignore` is needed.
- With no `--log-opts`, a secret added only while resolving a merge conflict is missed, because
  `git log -p` shows no diff for merge commits. The owner approved `--log-opts="--all --full-history --diff-merges=first-parent"`, and a test covers it.
  The v8.30.1 source appends these options after its own `log -p -U0`.
- With that option, a secret that arrives through a merge commit is reported twice, under two
  commits with two fingerprints. A `.gitleaksignore` entry would be needed for each. Expected but not
  tried: on a pull request, GitHub's temporary merge commit adds one whose fingerprint changes.
- Random made-up values: caught were a `ghp_` token, a 32-character `api_secret` or
  `access_token`, an environment-style `..._API_SECRET=`, a `password:` line and an
  `Authorization: token key:secret` line. **Missed** were a 16-character `api_key` value and a
  32-character value with no telling name beside it. The scan is a safety net, not proof.
- Without `--verbose`, a failing run reports how many leaks, not where.

Not verified:
- Who built the binary: the checksum comes from the same release as the file, so it detects a
  later change, not a bad release. No signature was checked.
- The real formats of Indian broker tokens. None were used, and no adapter notes give them.
- Betterleaks was not checked at all.

Files to create or change:
- .github/workflows/ci.yml
- tests/test_secret_scanning.py
- `.gitleaksignore`, only if needed.

Requirements:
- A separate job on push and pull request, with read-only permissions.
- Scans the full history on every run: checkout with `fetch-depth: 0`, then
  `gitleaks git --redact --no-banner --log-opts="--all --full-history --diff-merges=first-parent" .`
  (gitleaks puts `log -p -U0` in front of these).
- No `--verbose` in CI: the report includes commit authors' names and email addresses.
- The version and SHA-256 are written in the workflow; the job fails before unpacking if the
  checksum differs.
- Findings are redacted in the log: the log must not repeat the secret.
- No allow-list entry without a comment saying why.

Acceptance tests (must pass):
- The current repository passes.
- A made-up key in a provider's format fails, in a temporary local repository that the test
  creates. No branch is pushed. Never use a real key. The test needs the binary (`GITLEAKS_BIN`,
  or `gitleaks` on PATH): it is skipped without it, except in the scan job, where that fails.

## Finding the file when the job fails

The CI log gives only the number of leaks. To see where, run gitleaks 8.30.1 locally from the
repository root, on an up to date checkout of the branch that failed:

```
gitleaks git --redact --no-banner --verbose --log-opts="--all --full-history --diff-merges=first-parent" .
```

Each finding shows the file, line, commit and fingerprint, with the secret redacted. The output also
has the commit author's name and email address, so do not paste it anywhere public. On Windows, use
`gitleaks_8.30.1_windows_x64.zip` from the same release and check it against the release's checksums
file.

Out of scope: pre-commit hooks, GitHub's own secret scanning settings.

If a real secret is ever found: rotate it first. Removing it from history is not enough.

Sources:
- https://github.com/gitleaks/gitleaks (LICENSE, README, sources/git.go at v8.30.1)
- https://github.com/gitleaks/gitleaks/releases/tag/v8.30.1
- https://github.com/gitleaks/gitleaks-action (the licence that rules it out)
