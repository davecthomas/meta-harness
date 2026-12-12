# An admin says whether a safety score was right

Needs `docs/specs/goal-safety-badge.md` built first: the goal page shows a badge for the plan's safety score,
Safe, Check, Unsafe or Not scored.

## Why

Nothing says how often the score is wrong. An admin sets the thresholds from these answers.

## What we want

- An admin can say of any scored goal that the score was **right** or **wrong**, from the badge's hover. Each
  answer is an event (`goal_safety_judged`) with the score.
- Performance shows, for the time in view: the goals scored, how many read Check and Unsafe, and how many answers
  said the score was wrong.

Paths: src/meta_harness/planner/goal_safety.py, src/meta_harness/events/types.py,
tests/events/registered_schemas.json, src/meta_harness/tasks/performance.py,
console/src/features/goals/GoalSafety.tsx, console/src/features/performance, tests/planner/test_goal_safety.py,
tests/tasks

## Checks

- A planner test: an admin's answer records `goal_safety_judged` with the score, and anyone else is refused.
- `goal_safety_judged` is in `tests/events/registered_schemas.json`.
- A test: Performance counts the goals scored, those that read Check and Unsafe, and the answers that said wrong,
  for the time in view.
- A console test: the badge's hover offers Right and Wrong to an admin, and to no one else.
- `uv run pytest -q tests/planner tests/tasks tests/events` and `npm test` in `console/` pass.
