# P0-6: Structured logging with run_id and mode

Status: APPROVED with changes, 30 December 2026. Order: 5 of 7. Needs: P0-3, P0-4.

Goal: every log record is structured and carries run_id and mode.

Read first: CLAUDE.md, docs/decisions.md (Phase 0: 8).

Files to create or change:
- src/trading/core/log_setup.py
- tests/test_logging.py

Do not change: contract files.

Requirements:
- Stdlib `logging` with a structured formatter.
- run_id: `<mode>-<YYYYMMDDTHHMMSSZ>-<8 hex chars>`.
- Every record, including those from third-party libraries, carries run_id and mode.
- Mode is passed in as a value by the composition root; logging never branches on it.

Details:
- One JSON object per line on stderr.
- Fields: ts, level, logger, message, run_id, mode, plus any extras and exception text.
- `ts` comes from the injected Clock (simulated time in backtest).
- The time in run_id is the real start time in every profile, read through a RealClock, so
  backtest run_ids stay unique and meaningful. Comparisons between runs ignore run_id.
- As a safety net, fields whose names contain token, secret, password, api_key or authorization
  are replaced with `***`. This does not replace the rule never to log them.
- Tracebacks and exception messages may contain secrets (for example a request header in an HTTP
  error). The formatter must redact them or not log them. Field-name redaction does not cover this.
  The event bus already logs handler exceptions with tracebacks.

Acceptance tests (must pass):
- Output parses as JSON and has all fields.
- run_id matches the format, with a fake clock and fixed random source.
- Sensitive field names are redacted.
- A secret inside an exception message or traceback does not appear in the output.
- Configuring twice does not duplicate handlers.

Done when: pytest, ruff and mypy are clean.
