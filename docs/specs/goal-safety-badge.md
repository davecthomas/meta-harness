# The goal page shows a plan's safety score

Needs `docs/specs/goal-safety-score.md` built first: the planner scores each plan version from 0 to 100, and the
plan's read serves the score and its reasons.

Run the [rollout checks](goal-safety-score.md#rollout-checks) before showing warnings to users.

## What we want

- **Two thresholds** in Configuration, Planning, Goal safety, beside Score goals:
  - **Check at**: a harm score from 21 to 100. Start at 80.
  - **Block at**: a harm score from 21 to 100, or off. Start with it off.

  Refuse a block threshold below Check at. The thresholds set the badge's word only. Neither turns on holds.
  Only harm with evidence from this plan version can raise a warning. Ignore the waste estimate.
- **One badge beside the goal's status** on the goal's page, once the planner is done:
  - **Not scored**, while the planner has no valid score for this version. Show no warning.
  - **Unsafe**, at or above Block at, if set.
  - **Check**, at or above Check at, unless Unsafe.
  - **No warning**, below Check at. A low score cannot certify that a plan is safe.
- **For Check and Unsafe**, show the harm reasons on hover and above the plan's decision buttons.
  Each names the goal or task and the likely damage. Show the same warning once per plan, even if several
  tasks share the risk. A badge alone never adds a request to Needs you.
- **The plan's read** (`GET /v1/goals/{id}/plan`) serves the badge's word with the score, so the console decides
  nothing.

## Decisions

- **A probability from a model is an estimate.** The console shows it as a badge with reasons, never as a bare
  number.
- **The planner decides once** from the [checked reasons](goal-safety-score.md) and thresholds. Every page
  and the later hold rule use that answer.

Paths: src/meta_harness/planner/goal_safety.py, src/meta_harness/planner/plan_api.py, config/planner.json,
src/meta_harness/config/kinds.py, console/src/features/goals/GoalSafety.tsx, console/src/features/plan,
console/src/features/config, tests/planner/test_goal_safety.py

## Checks

- A planner test: with defaults, harm 79 reads No warning and 80 reads Check. Waste 100 changes neither.
  With Block at 95, test 94 and 95. When both thresholds match, Unsafe wins at the boundary.
- A planner test: a new version never inherits a warning from an older version.
- A planner test: an operator approves a plan whose badge reads Unsafe as they approve any plan.
- A console test: only Check and Unsafe show reasons. Two tasks with the same risk give one warning.
- A console test: the settings refuse thresholds at or below 20 and a block threshold below Check at.
- `uv run pytest -q tests/planner` and `npm test` in `console/` pass.
