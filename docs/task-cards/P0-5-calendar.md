# P0-5: Trading calendar

Status: APPROVED with changes, 30 December 2026. Order: 6 of 7. Needs: P0-3, P0-4, P0-6.

Goal: sessions, holidays and expiries computed from versioned data files.

Read first: CLAUDE.md, docs/decisions.md (Phase 0: 3, 7, 11), docs/design-spec.md section 5.2.

Files to create or change:
- src/trading/core/calendar.py
- src/trading/core/models.py (approved: `TradingSession`)
- src/trading/core/interfaces.py (approved: `session`, `previous_trading_day`,
  `next_trading_day`)
- docs/design-spec.md (5.2)
- config/calendars/README.md (file format and how to add official data)
- tests/fixtures/calendars/FAKE_*.yaml
- tests/test_calendar.py, tests/test_contracts.py

Do not change: types.py, events.py.

Requirements:
- **Never invent holidays or expiry dates.** All dates in this task are FAKE.
- `session(exchange, day) -> TradingSession | None`.
- `next_expiry` computes from per-underlying rule files and holidays; an expiry on a holiday moves
  to the previous trading day.
- The underlying to exchange mapping comes from the data files.
- Cross-checking with the instrument master is Phase 1.

Details:
- YAML files. Each has a version; expiry rules also have an effective-from date, because expiry
  weekdays have changed over time.
- A date or underlying not covered by the data raises an error. It is never treated as "no
  holidays".
- FAKE files carry `fake: true` and live under tests/fixtures/. The loader refuses them unless a
  test asks for them.
- `TradingSession` has exchange, day, open and close. Special sessions (including weekends) can be
  listed in the data.
- `is_open` includes the open time and excludes the close time.
- Previous and next trading day are strictly before and after the given day.
- `next_expiry` returns today on an expiry day until that session closes.
- `monthly_next_distinct` is the next monthly expiry not already given by weekly_nearest or
  weekly_next (spec 5.17).
- An explicit date that is not an expiry raises an error.

Acceptance tests (must pass, on FAKE data):
- Holidays, weekends, a special session and the open and close boundaries.
- Each expiry rule, the holiday shift and a rule change across effective dates.
- NSE and BSE holidays differ correctly.
- Uncovered dates and unmarked or unrequested FAKE files are rejected.

Done when: pytest, ruff and mypy are clean. The calendar is not usable for real dates until the
owner supplies official NSE and BSE data.
