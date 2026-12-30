# P1-8: Calendar coverage guard

Status: DRAFT, 30 December 2026. Not approved. Do not implement. Small card, outside the order of
the others. Needs: P0-5, P0-7.

Goal: paper and live do not start on a calendar that is about to run out (decisions 36 and 45).

Read first: CLAUDE.md, docs/decisions.md (31, 36, 45), src/trading/core/calendar.py,
src/trading/app/profiles.py, config/calendars/README.md.

Files to create or change (proposed):
- src/trading/core/calendar.py (say what each sessions file covers)
- src/trading/core/config.py (the calendar directory, if it has no config value)
- src/trading/app/profiles.py, src/trading/app/engine.py
- tests/test_profiles.py, tests/test_calendar.py

Do not change: contract files.

Requirements:
- Paper and live refuse to start unless every sessions file in the calendar directory covers at
  least today plus 60 days. Today is the date in Asia/Kolkata from the injected `Clock`.
- The error names the file and the date its coverage ends.
- Backtest and record are not affected. Only `app/` knows the mode.
- Paper and live cannot start at all yet, so the guard is tested on its own.

Acceptance tests (must pass, FAKE calendar files):
- Coverage ending exactly 60 days ahead starts; 59 days ahead refuses, naming file and date.
- With several files, the one that runs out is named.
- Backtest is not refused.

Done when: pytest, ruff and mypy are clean. **Human review:** a refusal to start.
