# P1-9: Lot size policy in the config

Status: DONE, 30 December 2026 (decisions 50 and 52). For the owner's review. Needs: P0-3,
P0-7.

Goal: a historical backtest states a fixed lot size, and record, paper and live cannot use it
(decisions 43 and 52).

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
- Record, paper and live refuse the fixed policy (decision 52). Only `app/` knows the mode.
- The run manifest entry belongs to the backtest phase, not this card.

Acceptance tests (must pass):
- Backtest accepts the fixed policy; record, paper and live refuse it.
- A zero, negative or non-integer value is refused.

Done when: pytest, ruff and mypy are clean. **Human review:** a refusal to start.

## Not done here

Nothing reads the setting yet. The backtest work that does must decide what an underlying missing
from `values` gets (it must not be a silent mix) and write the policy into the run manifest.
