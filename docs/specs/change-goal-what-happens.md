# The planner says what a change to a goal would do

## Why

`PATCH /v1/goals/{id}` with new repos saves them and drops each issue in a removed repo that has no task yet. It
plans again only when an issue held for its repo finds one (`repos_changed` in
`src/meta_harness/planner/service.py`). Tasks running in a removed repo go on. A plan waiting for approval still
names the old repo, so no one can approve it (`plans.problems`). Issues the goal created there stay open.
None of this is said before the save. The Change goal page (`docs/specs/change-goal-page.md`) says it first, and
this spec gives the page what to say.

## What we want

- **`GET /v1/goals/{id}/change`** answers what a change would do. It changes nothing and calls no model. Its query
  holds the change as the page has it:
  - `repos`: the goal's repos after the change, separated by commas.
  - `label`: the label after the change, empty for none.
  - `refs`: the issues the change adds, separated by commas.
  - `described`: `true` when the change edits the description or describes a change in words.
- **The answer:**
  - `removed` and `added`: the repos the change takes away and adds.
  - `running`: the goal's started tasks in a removed repo, by status: `running`, `taken_over` (a person took the
    task over, and it still runs), and `ready` or `review_unresolved` (parked on an open pull request). Each comes
    with `task_id`, `title`, `repo`, `status` and `pr_url`.
  - `not_started`: the goal's issues in a removed repo whose work has not started: no task yet, or a task that is
    `queued` or `blocked`. A blocked task has not started, just as a queued one has not. Each comes with `ref`,
    `title`, `repo` and `created`. `created` says whether the goal created the issue, by the rule
    `cancel_issues.py` uses. Only those can be closed.
  - `plan`: what the save does to the plan. `none` when the repos, the label and the issues stay as they are and
    `described` is false. Otherwise it follows the rules for a described change (`goal_changes_apply.py`): `now`
    when a planning run starts on save, `waits` while a run is drafting, and `kept` when the goal's state only
    keeps the change. `kept` comes with `why`. For a goal its budget stopped, `why` says the save plans the goal
    again if the new budget lets it go on.
  - `planning_usd`: the most the planning run may spend, the figure `GET /v1/goals/{id}/plan` serves now.
  - `refused`: each reason the save would be refused, in the words the save uses. These are the save's own checks:
    no repo left, no label and no picked issue left (`store.update`), a repo the person can't push to
    (`goal_repos`), and a sysadmin goal's fixed fields.
- **One function decides.** `src/meta_harness/planner/goal_edits.py` holds `what_happens(conn, goal, change)`.
  This route and the save (`docs/specs/change-goal-save.md`) both call it, so the page never says one thing while
  the save does another.
- **`POST /v1/goals/{id}/repos/pick`** asks Muxxy to pick the goal's repos again. It calls `repo_pick.pick` under
  `Work.for_goal`, as the planner does for a goal saved with none. Its body is `{statement}`: the description as
  the page holds it, which may not be saved yet. It saves nothing and answers `{repos: {name: reason}}`. An empty
  answer means Muxxy found none. The page then shows the `no_repo_found` need's sentence (`actions.py`). The pick
  is a paid model call, so Muxxy records it as the goal's spend, as it does for any repo pick.
- **A goal that has ended.** Both routes refuse a met or canceled goal with `goal_changes.GoalClosed`.
- `service.py` registers both routes. Their code lives in `goal_edits.py`.

Paths: src/meta_harness/planner, tests/planner

## Tests

- A change that removes a repo lists the goal's `running`, `taken_over`, `ready` and `review_unresolved` tasks
  there in `running`. It lists the issues with no task, or a `queued` or `blocked` one, in `not_started`, and marks
  which ones the goal created.
- A change with the same repos and label, no `refs` and `described` false has `plan` set to `none`.
- `plan` is `now` for a planning goal with no run drafting, `waits` while one drafts, and `now` for an active goal.
  These match what `goal_changes_apply.revise` does.
- `refused` names a change that leaves no repo, and one that leaves no label and no picked issue, in the save's
  words.
- The preview changes no row and records no event.
- `POST /v1/goals/{id}/repos/pick` answers the pick for the description sent and saves nothing. It refuses a
  closed goal. The test replaces `repo_pick.pick`, so no model runs.
