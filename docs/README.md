# Documentation index

| File | What it is | When to read it |
|---|---|---|
| design-spec.md | Core engine design specification: requirements, modules (5.1 to 5.18), dependencies, lifecycle, backtest design, failure handling, tests | Before any task. Read the section for the module you are changing. |
| implementation-plan.md | Phases 0 to 9, tasks (P0-1 ...), milestones, release gates, risks | To find a task's goal and milestone |
| decisions.md | Decisions made outside the two documents above, plus open questions | Before touching data, storage, scope or broker work |
| adapter-notes/zerodha.md | What Zerodha's own pages say about login, data, limits, terms and order calls, with sources; what is not verified | Before any broker, instrument or feed work |
| task-cards/ | One card per task: goal, files to touch, acceptance tests | Start every session from one card |
| runbook-m1-login.md | What the owner does for the real M1 login: sample dumps, variable names, steps | Before P1-2 and P1-5 |
| strategies/short-premium-supertrend.md | The owner's short-premium strategy: not scheduled, after M5; what it needs | Before changing a contract that touches orders, strikes or features |
| milestone-M0.md | Phase 0 acceptance items, their tests, and what CI has run | To check what Phase 0 covers |
| milestone-M3.md | Phase 3: what is built, verified and unverified, and what the owner did | Before declaring M3, and before Phase 4 |

Source of truth: if documents disagree, the specification wins, then decisions.md, then the plan.
The contract files (src/trading/core/types.py, events.py, models.py, interfaces.py) define the module boundaries in code.
