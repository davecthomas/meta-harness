# The goal page shows a plan's safety score

Needs `docs/specs/goal-safety-score.md` built first: the planner scores each plan version from 0 to 100, and the
plan's read serves the score and its reasons.

## What we want

- **Two thresholds** in Configuration, Planning, Goal safety, beside Score goals:
  - **Ask an admin at**: a percentage. 50 when shipped.
  - **Block at**: a percentage, or off. Off when shipped.

  The settings refuse a block threshold below the ask threshold. They set the badge's word and nothing else:
  approving a plan works as it does now, whatever its score.
- **One badge beside the goal's status** on the goal's page, once the planner is done:
  - **Safe**, below the ask threshold.
  - **Check**, at or above it.
  - **Unsafe**, at or above the block threshold, when blocking is on.
  - **Not scored**, while there is no score.
- **The reasons on hover**, three at most, each a sentence.
- **In the plan's decision box**, when the badge is not Safe: the reasons, above the buttons, as a review's open
  problems are. A plan that is Safe says nothing more.
- **The plan's read** (`GET /v1/goals/{id}/plan`) serves the badge's word with the score, so the console decides
  nothing.

## Decisions

- **A probability from a model is an estimate.** The console shows it as a badge with reasons, never as a bare
  number.
- **The reasons** are shown as the model wrote them, cut to length.

Paths: src/meta_harness/planner/goal_safety.py, src/meta_harness/planner/plan_api.py, config/planner.json,
src/meta_harness/config/kinds.py, console/src/features/goals/GoalSafety.tsx, console/src/features/plan,
console/src/features/config, tests/planner/test_goal_safety.py

## Checks

- A planner test: the plan's read serves Safe, Check, Unsafe and Not scored by the thresholds.
- A planner test: an operator approves a plan whose badge reads Unsafe as they approve any plan.
- A console test: the badge for each state, the reasons on hover, and the reasons in the decision box above
  its buttons for a plan that is not Safe.
- A console test: the settings refuse a block threshold below the ask threshold, and save.
- `uv run pytest -q tests/planner` and `npm test` in `console/` pass.
