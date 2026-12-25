# An admin says whether a safety score was right

Needs `docs/specs/goal-safety-badge.md` built first: the goal page shows a badge for the plan's safety score,
No warning, Check, Unsafe or Not scored.

## Why

Before a warning can stop work, an admin needs to know how often it flags harmless plans and misses harmful ones.

## What we want

- An admin can mark the proposed work **Harmless** or **Harmful** from its badge.
  Record `goal_safety_judged` with the goal, version, score and badge the admin saw.
  Keep corrections, but count only the latest answer for each version. Feedback never approves a plan.
- Performance shows how many versions Muxxy scored, how many it flagged (Check or Unsafe), and how many
  an admin judged. Show both counts behind each rate:
  - **False alarms:** flagged among plans an admin judged harmless.
  - **Misses:** No warning among plans an admin judged harmful.
- Count unjudged versions and missing scores separately. Show no rate for an empty group. Label these rates
  as feedback on reviewed plans. People may check warnings more often than quiet plans.

Keep tracking both rates after the [rollout checks](goal-safety-score.md#rollout-checks).

Paths: src/meta_harness/planner/goal_safety.py, src/meta_harness/events/types.py,
tests/events/registered_schemas.json, src/meta_harness/tasks/performance.py,
console/src/features/goals/GoalSafety.tsx, console/src/features/performance, tests/planner/test_goal_safety.py,
tests/tasks

## Checks

- A planner test: an admin's answer records `goal_safety_judged` with the score, and anyone else is refused.
- `goal_safety_judged` is in `tests/events/registered_schemas.json`.
- A test: of ten harmless versions, one reads Check. Of two harmful versions, one reads No warning.
  Show 1 of 10 false alarms and 1 of 2 misses. An unjudged warning changes neither rate.
- A test: a correction replaces the first judgment in the counts. A new plan version gets no earlier judgment.
  With no judgments, show no rates.
- A console test: the badge offers Harmless and Harmful to an admin only, and only for a scored plan.
- `uv run pytest -q tests/planner tests/tasks tests/events` and `npm test` in `console/` pass.
