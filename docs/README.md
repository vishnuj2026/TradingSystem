# Documentation index

| File | What it is | When to read it |
|---|---|---|
| design-spec.md | Core engine design specification: requirements, modules (5.1 to 5.18), dependencies, lifecycle, backtest design, failure handling, tests | Before any task. Read the section for the module you are changing. |
| implementation-plan.md | Phases 0 to 9, tasks (P0-1 ...), milestones, release gates, risks | To find a task's goal and milestone |
| decisions.md | Decisions made outside the two documents above, plus open questions | Before touching data, storage, scope or broker work |
| task-cards/ | One card per task: goal, files to touch, acceptance tests | Start every session from one card |

Source of truth: if documents disagree, the specification wins, then decisions.md, then the plan.
The contract files (src/trading/core/types.py, events.py, models.py, interfaces.py) define the module boundaries in code.
