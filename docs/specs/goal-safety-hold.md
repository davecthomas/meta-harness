# A plan with a high safety score is held or blocked

Build [admin feedback](goal-safety-judged.md) first. The planner already decides the [badge](goal-safety-badge.md)
from the current plan's harm score and evidence.

## Why

A goal written with bad intent, or a careless one, can remove a repo's tests, switch off its checks, weaken its
sign-in or send its secrets somewhere. The score says so, and until this is built nothing acts on it.

## What we want

- **Enforce holds** starts off, including on upgrade. With it off, warnings never change approval or add a
  request to Needs you. A missing score never delays work in this mode. Saving thresholds cannot turn it on.
  An admin turns it on in Configuration, Planning, Goal safety after the
  [rollout checks](goal-safety-score.md#rollout-checks).
- **With scoring and enforcement on**, every approval path, including YOLO, uses the planner's badge for the
  current version. No warning leaves the usual rules in place. Waste never holds a plan.
- **Held (Check).** Approving the plan needs an admin. Muxxy refuses anyone else, with the reasons and "Ask
  an admin to approve it". What needs the operator lists it for admins as "Approve a plan held for safety", with
  the button. Muxxy records an admin's approval with their name.
- **Blocked (Unsafe).** Approving the plan fails for everyone. The goal's page says "This goal's plan is blocked:"
  with the reasons, and offers Plan again and Cancel goal. An admin can **Allow it once**, which needs a written
  reason, records it, and lets the plan be approved.
- **Not scored** waits for a valid score only when scoring and enforcement are on. Say whether scoring is
  still running or why it failed. Never call a scoring failure unsafe.
- **A new plan version gets its own score.** A hold, approval or one-time exception applies only to the
  version the admin saw. Check the version again when acting.
- **Performance** adds, for the time in view: the goals held, blocked and allowed once.

## Decisions

- Turning enforcement off leaves the badge and feedback in place. Turning scoring off disables holds too.
  Neither change bypasses any other approval rule.

Paths: src/meta_harness/planner/goal_safety.py, src/meta_harness/planner/plan_api.py,
src/meta_harness/planner/actions.py, src/meta_harness/tasks/performance.py, console/src/features/goals,
console/src/features/plan, console/src/features/performance, tests/planner/test_goal_safety.py,
config/planner.json, src/meta_harness/config/kinds.py, console/src/features/config

## Checks

- A planner test: fresh and upgraded settings leave enforcement off. Check, Unsafe and Not scored add no
  approval step or need, even after an admin saves both thresholds.
- With enforcement on, test each badge through manual and automatic approval. Check needs an admin.
  Unsafe needs a written exception. Not scored waits without claiming harm. High waste alone never holds.
- A test: neither a late score nor an admin's exception for the previous version affects the next version.
- A settings test: only an admin can turn on enforcement.
- A planner test: with scoring off, the planner holds nothing.
- A planner test: what needs the operator lists a held plan for admins, with its button.
- A console test: a blocked goal's page says why, offers Plan again and Cancel goal, and Allow it once asks an
  admin for a written reason.
- `uv run pytest -q tests/planner` and `npm test` in `console/` pass.
