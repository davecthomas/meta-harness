# A plan's tasks grouped by repo, and each group's spend

## Why

The plan page groups a plan's tasks by stage only. An operator approving a plan that changes several repos cannot see
at a glance what each repo gets, and no group says what it may spend.

## What we want

- Over the plan's new tasks, the drafts the stage groups hold (kept issues are left out of the groups, the repo test
  and the sums), a two-way switch: "By stage" (the default) and "By repo". It shows only while the operator decides
  on the plan, where the stage groups show, and not on an approved plan. It shows only when those tasks are in more
  than one repo.
- By repo, the repo's name and its task count head each group. A task's stage shows on its row. Repo groups fold to
  their task count at the same number of tasks as the stage groups do.
- Each group, by stage or by repo, shows the most its tasks may spend, as "up to $X". That is the sum of each task's
  spend limit for its size. The limits are the ones the glance uses (`plan_api._limits`, the owner's own limits
  included). The plan read serves each task's size, and its limit as `limit_usd`. `owners.drop_spend` leaves that field out for a
  reader who may not see the goal's spend, and the console then shows no amount. The console sums the limits. A group with an unsized
  task shows no amount. A task counts as unsized when it has no size or its size has no spend limit. A task added
  or edited and not yet saved counts as unsized too.
- The address holds the choice as `?group=repo`. With no parameter, the page shows tasks by stage. A reload keeps
  the choice. When the plan's tasks are in one repo, the page shows them by stage, whatever the address says.

## Where

Paths: console/src/features/goals, console/src/features/plan, src/meta_harness/planner/plan_api.py, src/meta_harness/planner/plan_view.py

## Checks

- A console test: the switch shows only for a plan in more than one repo; by repo, each task is in its repo's
  group with its stage; each group's amount is the sum of its tasks' limits, and no amount with an unsized task.
- A test in tests/planner/test_plan_view.py: each task in the plan read has its size's limit, with the owner's own
  limits included. A reader who may not see spend gets no limit.
- `npm test` in `console/` and `uv run pytest -q tests/planner` pass.
