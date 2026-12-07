# The planner picks a goal's repos

One pull request. What Muxxy does today is in `docs/technical-design.md`.

## Problem

- An operator picks a goal's repos one at a time on New goal, before anyone has looked at the problem.
- The planning run clones only the goal's first repo (`planning.py`). The planner writes a plan that changes several
  repos without reading the others.
- Code falls back to the goal's first repo when an issue or a draft names none (`planning.py`, `ready.py`,
  `sweep.py`, `draft_sizes.py`, `plan_review.py`, `trackers/jira.py`). Nobody sees that choice.

## What we want

- **New goal:** Repositories becomes optional. Left empty, the planner picks from the repos the operator can push to.
  Filled in, the planner picks from those.
- **Planning:** the planning run gets the list of repos the planner may pick from: each one's name, description, main
  language and last push. The planner names the repos it needs to read. The control plane clones each one
  read-only, beside the others, as it clones the first repo today.
- **The plan:** each task names the one repo it changes, with the planner's reason. The Plan page shows each task's
  repo, and the operator can change it before approval, picked from the same list.
- **Approval:** approving the plan sets the goal's repos to its tasks' repos. The goal page and the Goals list say
  "Chosen by the plan" until then.
- **No fallback:** nothing falls back to the goal's first repo. An issue or a task with no repo takes the plan's
  choice. With none, Muxxy holds it with a button that picks its repo.

## Rules

- The sandbox never holds a GitHub credential. The control plane makes every clone.
- Cloning several repos changes the run workflow, so it goes behind `workflow.patched("plan-reads-repos")`, with a
  recorded history, and keeps the old ones.
- No test calls GitHub or a model.

## Checks

- The zero-cost end-to-end check saves a goal with no repos over two local repos. The plan picks both, and approval
  sets them.
- A test fails any code that falls back to `goal["repos"][0]`.
