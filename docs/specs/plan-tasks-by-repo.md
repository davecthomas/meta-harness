# A plan's tasks grouped by repo, and each group's spend

## Why

The plan page groups a plan's tasks by stage only. An operator approving a plan that changes several repos cannot see
at a glance what each repo gets, and no group says what it may spend.

## What we want

- Over the plan's tasks, a two-way switch: "By stage" (the default) and "By repo". It shows only when the plan's
  tasks are in more than one repo.
- By repo, the repo's name and its task count head each group. A task's stage shows on its row.
- Each group, by stage or by repo, shows the most its tasks may spend, as "up to $X". That is the sum of each task's
  spend limit for its size. The limits are the ones the glance uses (`plan_api._limits`, the owner's own limits
  included). The plan read serves each task's size and limit, and the console sums them. A group with an unsized
  task shows no amount. A task counts as unsized when it has no size or its size has no spend limit. A task added
  or edited and not yet saved counts as unsized too.
- The address holds the choice as `?group=repo`. With no parameter, the page shows tasks by stage. A reload keeps
  the choice. When the plan's tasks are in one repo, the page shows them by stage, whatever the address says.

## Where

Paths: console/src/features/goals, console/src/features/plan, src/meta_harness/planner/plan_api.py, src/meta_harness/planner/plan_view.py, docs/technical-design.md

## Checks

- A console test: the switch shows only for a plan in more than one repo; by repo, each task is in its repo's
  group with its stage; each group's amount is the sum of its tasks' limits, and no amount with an unsized task.
- A planner test: the plan read serves each task's size and limit from `plan_api._limits`, the owner's own limit
  included. A task whose size has no limit gets none.
- `npm test` in `console/` and `uv run pytest -q tests/planner/test_plan_view.py` pass.
