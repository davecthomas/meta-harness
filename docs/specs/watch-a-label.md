# A goal that watches a label and fixes each issue that gets it

Status: asked for by the owner on 2026-11-29 (VL-14591). Not built.

## Why

A team labels issues it wants fixed, such as "security", and wants each one fixed as it comes, with no one
starting a goal for it. Today a goal with a label takes in every open issue that has the label, including one
that gets the label after the goal started. It still stops in three ways:

- It closes once every issue it holds has closed. A label that stays quiet for a day ends the goal.
- A goal whose label has no issue yet waits for one, then closes after that one.
- It takes issues in at every sweep. Nothing lets it take them in only overnight.

## The flow

On New goal, an operator picks the repos and the label, as now, and turns on **Keep watching this label**.
Then they choose when it takes issues in:

- **As they come**: at every sweep, as goals do now.
- **Once a day**: at a time they pick, in their own time zone. An issue labeled at noon waits for the night.

Auto-merge is the goal's switch as it is now. With it on, each fix merges when its checks and review pass.
With it off, each fix waits as a pull request ready for someone to review and merge.

The goal starts, and stays active with no issues. Its page says what it watches, when it looks next, and what
it took in last.

## What changes

- **A goal is `watching`.** A new field on the goal: `watch`, either off, `always` or a daily time with its
  time zone. A watching goal is never met: the sweep's met check skips it (`sweep._complete_if_met`).
- **A daily goal takes in only at its time.** Its sweep still watches its pull requests and tasks at every
  pass, and takes new issues in once a day, at the first sweep after its time. The issues it took in run at
  once, as any task does.
- **No plan.** A watching goal is not planned. Each issue is the work, so it goes straight to a task, sized and
  split as the sweep does now. The planning setting "Every goal" leaves a watching goal out.
- **New or edited.** The next intake takes in an issue that gets the label later, as now. When someone reopens
  an issue the goal fixed, the goal takes it in again, as a new task.
- **Stop watching.** A button on the goal's page turns `watch` off. The goal then takes nothing new, and the sweep
  closes it once its work ends, as it does any goal. Cancel stays as it is.
- **Spend.** A watching goal needs a budget, with "stop at the budget", shipped at $100. When its spend
  reaches it, the goal stops taking issues in, and the operator's list asks them to raise the budget or stop watching,
  as a budget stop does now (`planner/needs.py`). The budget counts from the goal's start; a person raises it
  when they want more.
- **Trackers.** It works with every tracker that lists open issues by label: GitHub, Jira and Muxxy's own.

## Out of scope

- A schedule other than once a day.
- A query beyond one label, such as a label and a priority.
- A budget that resets each month.

## Checks

- A planner test: a watching goal with no issue stays active through a sweep; one with every issue closed
  stays active; turning watching off lets it be met.
- A planner test: a daily goal takes a new issue in at the first sweep after its time, and not before, in the
  goal's time zone; every sweep still watches its pull requests.
- A planner test: a reopened issue the goal fixed becomes a new task.
- A planner test: a watching goal is not planned under "Every goal".
- A planner test: at its budget, a watching goal takes nothing in, and the operator's list says so with a
  button to raise the budget.
- A console test: New goal offers Keep watching this label with its two choices, the goal page says what it
  watches and when it looks next, and Stop watching turns it off.
- `uv run pytest -q tests/planner` and `npm test` in `console/` pass.
