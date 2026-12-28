# The planner's goal, plan and issue parts say what they do

Part of `docs/specs/voice-everywhere.md`. A route declares its words with `src/meta_harness/spoken.py`.

## Why

Most of what a person does to a goal's plan and issues is in the planner's own modules, each of which registers
its routes: approving and fixing a plan, sizing and splitting an issue, setting one aside, the budget, next steps,
specs and narratives. Each needs its words before Muxxy can find it by voice.

## What we want

- **Every route a person can call in these modules** gets a `Spoken` entry, or an `Unspoken` one with why:
  `acts_as_api.py`, `aside_api.py`, `base_fix.py`, `budget_api.py`, `cancel_issues.py`, `close_removed.py`,
  `enrich.py`, `fix_issue.py`, `goal_changes.py`, `goal_cleanup.py`, `issue_finder.py`, `narratives.py`,
  `needs.py`, `next_steps.py`, `overview.py`, `plan_api.py`, `ready_api.py`, `restart_checks_api.py`,
  `similar_goals.py`, `sizing_api.py`, `spec_files.py`, `specs.py`, `undo_split.py`,
  `unstick_api.py` and `watch.py`, all under `src/meta_harness/planner`.
- **`says` uses the console's words**, starting from the sentence of the console command that runs the route
  (`console/src/features/goals/goalCommands.ts`, `planCommands.ts`, `issueCommands.ts` and `needCommands.ts`).
- **An issue is said by its ref or its title.** Each route that acts on one of a goal's issues (run-anyway, split,
  split-drafts, set-aside/retry, undo-split, fix-draft and fix-accept) takes it as a new optional `words` field,
  such as "issue 12 in the web app" or "the export button issue". The field is declared with `Input.words()`, since
  it holds a ref or a title. `ref` stays as the console sends it, and a route that gets both uses `ref`. The route
  resolves `words` to a ref. It finds the issue among the goal's,
  as the goal's Work tab lists them, and refuses a name that fits none or several, with a reason that lists
  those that fit. A route that can't take an issue that way is `Unspoken`, and its reason names the page that
  does it. `close` in `close_removed.py` takes the issue in its path, which can't hold free words, so it is
  `Unspoken`. `POST /v1/goals/{goal_id}/issues/statuses` takes lists in `include` and `leave_out`, so this rule
  does not cover it.
- **A spec or an uploaded file** can't be said. The routes in `spec_files.py` that return a file's text are
  `Unspoken`. `POST /v1/goals/draft-from-spec` is already spoken, in `spec_draft.py`, and it is a `question`.
  This spec does not change that file.
- **A next step** is said by its title, as the Overview lists the goal's next steps.
- **These entries run at once.** They are in `AT_ONCE` (`console/src/features/speech/spoken.ts`), and they have
  no words yet. Set `at_once` on each:
  - `POST /v1/goals/{goal_id}/watch`, both turning the watch on and stopping it
  - `POST /v1/goals/{goal_id}/plan/review`
  - `POST /v1/goals/{goal_id}/base-rerun`
- This spec empties `tests/spoken_waiting/planner_parts.txt` and deletes it.

Paths: src/meta_harness/planner/acts_as_api.py, src/meta_harness/planner/aside_api.py,
src/meta_harness/planner/base_fix.py, src/meta_harness/planner/budget_api.py, src/meta_harness/planner/cancel_issues.py,
src/meta_harness/planner/close_removed.py, src/meta_harness/planner/enrich.py, src/meta_harness/planner/fix_issue.py,
src/meta_harness/planner/goal_changes.py, src/meta_harness/planner/goal_cleanup.py,
src/meta_harness/planner/issue_finder.py, src/meta_harness/planner/narratives.py, src/meta_harness/planner/needs.py,
src/meta_harness/planner/next_steps.py, src/meta_harness/planner/overview.py, src/meta_harness/planner/plan_api.py,
src/meta_harness/planner/ready_api.py, src/meta_harness/planner/restart_checks_api.py,
src/meta_harness/planner/similar_goals.py, src/meta_harness/planner/sizing_api.py,
src/meta_harness/planner/spec_files.py, src/meta_harness/planner/specs.py,
src/meta_harness/planner/undo_split.py, src/meta_harness/planner/unstick_api.py, src/meta_harness/planner/watch.py,
tests/spoken_waiting/planner_parts.txt, tests/planner

## Tests

- Every route in these modules that a person can call is spoken or `Unspoken`, once the list is gone.
- A route that takes an issue by `words` finds it by ref and by title, and refuses a name that fits none or
  several, with the issues that fit.
- A route that takes a spec file's text is `Unspoken`. `POST /v1/goals/draft-from-spec` stays a `question`, and
  this spec does not edit `spec_draft.py`.
- The watch, plan-review and base-rerun entries are `at_once`.
