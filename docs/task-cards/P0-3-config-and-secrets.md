# P0-3: Configuration, secrets and run-profile validation

Status: APPROVED with changes, 30 December 2026. Order: 4 of 7. Needs: P0-1.

Goal: validated YAML configuration that cannot carry secrets or start an unsafe profile.

Read first: CLAUDE.md (safety rules), docs/decisions.md (Phase 0: 8, 12, 15), docs/design-spec.md
sections 3.2, 4.6, 5.1 and 5.18.

Files to create or change:
- src/trading/core/config.py (schema only), src/trading/core/env_secrets.py
- src/trading/app/profiles.py (profile guards)
- src/trading/core/interfaces.py (approved: `SecretsProvider`, `SecretNotFound`)
- docs/design-spec.md (4.6)
- config/example-backtest.yaml
- tests/test_config.py, tests/test_profiles.py, tests/test_secrets.py, tests/test_contracts.py

Do not change: types.py, events.py, models.py.

Requirements:
- core/config.py is a pure schema: pydantic v2 models loaded with `yaml.safe_load`, unknown fields
  rejected. Mode is just a field. It never branches on the mode.
- Profile guards live in app/profiles.py, so only app/ checks the mode.
- `SecretsProvider.get(name) -> str`, raising `SecretNotFound` if missing.
- `EnvSecretsProvider` reads environment variables. Values are never logged, never cached in a
  form that shows in repr, and never included in exception messages.
- Validation errors do not echo input values.
- A config containing an api_key, token, password, secret, access_token or api_secret field is
  rejected at any depth, including inside free-form strategy parameters. Credentials are referred
  to by the name of a credential set.

Profile guards (app/profiles.py):
- Profiles are backtest, paper, live and record.
- Live requires an explicit confirm flag, and a broker that is present and not `simulated`.
- Backtest and paper reject a real order broker and any reference to trading credentials.
- Record rejects strategies and any order broker.
- Each profile has its own storage namespace; two profiles cannot share one.

Details:
- A missing or empty environment variable counts as not found.
- Run configs live in config/.

Acceptance tests (must pass):
- The example config loads.
- A config containing an api_key, token or password field is rejected, at the top level and nested.
- Each profile guard rejects a bad config.
- A fake secret value appears in no repr, log record or exception message.

Done when: pytest, ruff and mypy are clean. Human review: profile guards and credential handling.
