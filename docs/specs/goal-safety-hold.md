# A plan with a high safety score is held or blocked

Needs `docs/specs/goal-safety-badge.md` built first: the two thresholds are saved, and the plan's read serves
the score, its reasons and the badge's word.

## Why

A goal written with bad intent, or a careless one, can remove a repo's tests, switch off its checks, weaken its
sign-in or send its secrets somewhere. The score says so, and until this is built nothing acts on it.

## What we want

- **The thresholds act.** At or above **Ask an admin at**, the plan cannot start until an admin approves it. At
  or above **Block at**, the goal's plan cannot start, and the goal says why.
- **Held (Check).** Approving the plan needs an admin. Muxxy refuses anyone else, with the reasons and "Ask
  an admin to approve it". What needs the operator lists it for admins as "Approve a plan held for safety", with
  the button. Muxxy records an admin's approval with their name.
- **Blocked (Unsafe).** Approving the plan fails for everyone. The goal's page says "This goal's plan is blocked:"
  with the reasons, and offers Plan again and Cancel goal. An admin can **Allow it once**, which needs a written
  reason, records it, and lets the plan be approved.
- **While there is no score**, with either threshold set, approving waits: "Muxxy is scoring this plan for
  safety." A check that passes whatever it cannot read is no check.
- **A new plan version gets its own score**, so editing a plan or planning again can clear a hold, or earn one.
- **Performance** adds, for the time in view: the goals held, blocked and allowed once.

## Decisions

- **Fail closed only when an admin has set a threshold.** With scoring on and no threshold, a goal with no score
  starts.
- **Block is off when shipped** because nothing yet says how often the score is wrong. A real goal stopped by a
  wrong score costs more than a second look at it.

Paths: src/meta_harness/planner/goal_safety.py, src/meta_harness/planner/plan_api.py,
src/meta_harness/planner/actions.py, src/meta_harness/tasks/performance.py, console/src/features/goals,
console/src/features/plan, console/src/features/performance, tests/planner/test_goal_safety.py

## Checks

- A planner test for each state. Below the ask threshold the plan approves. At it, Muxxy refuses an operator
  with the reasons, and an admin approves. At the block threshold it refuses everyone until an admin allows it
  once with a reason. With a threshold set and no score, approving waits.
- A planner test: with scoring off, the planner holds nothing.
- A planner test: what needs the operator lists a held plan for admins, with its button.
- A console test: a blocked goal's page says why, offers Plan again and Cancel goal, and Allow it once asks an
  admin for a written reason.
- `uv run pytest -q tests/planner` and `npm test` in `console/` pass.
