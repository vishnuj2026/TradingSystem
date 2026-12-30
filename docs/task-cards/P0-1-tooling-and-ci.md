# P0-1: Package layout, dependencies, tooling and CI

Status: APPROVED, 30 December 2026. Order: 1 of 7.

Goal: the package skeleton, dependencies and CI are in place, and the rules are checked by tests.

Read first: CLAUDE.md, docs/decisions.md (Phase 0: 1, 4, 8, 9, 15, 16, 19), docs/design-spec.md
sections 6 and 10.

Already done: src layout, pyproject.toml, pytest, ruff and mypy configuration, .gitignore.

Files to create or change:
- pyproject.toml
- .github/workflows/ci.yml
- `__init__.py` for app, instruments, feeds, hub, features (and library), strategies, execution
  (and brokers), sessions, portfolio, storage, reporting and tools under src/trading/
- tests/test_architecture.py

Do not change: contract files (types.py, events.py, models.py, interfaces.py).

Requirements:
- Runtime dependencies: `pydantic>=2`, `PyYAML`, `tzdata`. Dev: add `types-PyYAML`.
- CI runs `ruff check src tests`, `mypy src` and `pytest` on push and pull request.
- CI matrix: ubuntu-latest on 3.11 and 3.12; windows-latest on 3.12 only.
- No `ruff format --check` yet.
- The architecture test reads imports with `ast` and checks them against a plain package-level
  allow-list, the same as the dependency table in CLAUDE.md. A package may import itself. There
  are no "interfaces only" or "read only" exceptions.
- `__main__.py` may import only `app`. `tools/` may import any module. Nothing imports `tools`.
- `tools/` follows the same lint rules as everything else.

Acceptance tests (must pass):
- Every package in the layout imports.
- The architecture test passes on the tree and fails on a sample forbidden import (core importing
  app, the hub importing feeds, execution importing portfolio, feeds importing sessions,
  `__main__.py` importing core, app importing tools).
- A package with no entry in the allow-list fails the test.
- A `Mode` comparison or a `datetime.now()` call in tools/ fails.
- No module outside app/ compares against `Mode` members, with no exceptions (spec 5.1).
- No module calls `datetime.now()` or `time.time()`, except RealClock in core/clock.py.
- `ZoneInfo("Asia/Kolkata")` loads.

Done when: pytest, ruff and mypy are clean locally on 3.12, and the summary states whether CI has
actually run. It runs only once the owner has connected the GitHub remote.
