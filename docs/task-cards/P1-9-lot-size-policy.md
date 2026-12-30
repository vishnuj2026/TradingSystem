# P1-9: Lot size policy in the config

Status: APPROVED with changes, 30 December 2026 (decision 50). **Waits for the owner's
go-ahead. Do not implement yet.** Needs: P0-3, P0-7.

Goal: a historical backtest states a fixed lot size, and paper and live cannot use it (decision 43).

Read first: CLAUDE.md, docs/decisions.md (15, 43), src/trading/core/config.py,
src/trading/app/profiles.py.

Files to create or change (proposed):
- src/trading/core/config.py, src/trading/app/profiles.py
- config/example-backtest.yaml
- tests/test_config.py, tests/test_profiles.py

Do not change: contract files.

Requirements:
- A setting `lot_size_policy`, with the policy `fixed` and the values NIFTY 65 and SENSEX 20.
  Proposed shape: `lot_size_policy: {policy: fixed, values: {NIFTY: 65, SENSEX: 20}}`. Without
  the setting, lot sizes come from instrument data.
- Values are whole numbers above zero; an unknown policy or field is refused.
- Paper and live refuse the fixed policy. Only `app/` knows the mode.
- Record is not addressed by decision 43: propose that it refuses too.
- The run manifest entry belongs to the backtest phase, not this card.

Acceptance tests (must pass):
- Backtest accepts the fixed policy; paper and live refuse it.
- A zero, negative or non-integer value is refused.

Done when: pytest, ruff and mypy are clean. **Human review:** a refusal to start.
