# One save changes a goal and plans it once

Needs `docs/specs/change-goal-what-happens.md` built first: `goal_edits.what_happens`.

## Why

A person fixing a goal often changes several things at once: the repos, the description, the budget. Today each
is a save of its own. Each may start its own planning run, and none deals with the work left in a removed repo.
One save should make the whole change and pay for one plan.

## What we want

- **`POST /v1/goals/{id}/change`** takes the whole change:
  - `fields`: the goal's settings as `PATCH /v1/goals/{id}` takes them (`GoalPatch`), plus `repo_reasons` (from
    Let Muxxy pick again) and `adversarial_review`.
  - `refs`: the issues to add.
  - `text`: a change described in words, at most 4000 characters, as `POST /v1/goals/{id}/changes` takes it.
  - `running`: `cancel` or `finish`, for the goal's started tasks in a removed repo. It is required when there
    are any.
  - `close_not_started`: whether to close the issues that leave the goal, of those the goal created.

  The request's model refuses any other field. So a setting fixed when the goal was created can't be sent: the
  source, the tracker and its settings, the spec, Create an epic, Plan only and Start after.
- **The steps, in this order, under the goal's sweep lock** (the lock `POST /v1/goals/{id}/cancel` takes):
  1. `what_happens` works out the change. A reason in `refused` refuses the save with `inbound.Refused`, and
     the route saves nothing. It also refuses a removed repo with started tasks and no `running`: "Choose what
     happens to the tasks running in {repos}."
  2. With `close_not_started`, the route closes the issues in `not_started` that the goal created, as not planned.
     It does this first, while the goal still holds them: the next step deletes the rows of those with no task,
     and `cancel_issues.close_created` closes only issues the goal still holds. The closing comment comes from
     `cancel_issues.reason`, which gains a case for this save: "Closed as not planned: {person} moved the goal
     this issue was created for off {repo}." No issue is told the goal was canceled. Other issues stay open.
  3. The route saves the fields with `change`. As with a PATCH, that drops each issue with no task in a removed repo
     and records `issue_dropped` for it. An issue held for its repo goes to one of the new repos
     (`issue_repo.place`), as `repos_changed` does, but without that function's own planning run.
  4. When the fields change `max_usd`, `budget_mode` or `budget_overage_percent`, the route runs
     `budget_api.changed`, as PATCH does. A goal its budget stopped goes back to work, and tasks waiting on the
     budget look again. A failure here is logged as PATCH logs it, and adds a line to `done.errors`.
  5. Each issue in `not_started` with a `queued` or `blocked` task leaves the goal as Remove from goal does
     (`drop_issue`), which cancels the task at once. A blocked task left in the goal could start in the removed
     repo once the new plan is approved.
  6. With `running: cancel`, each task in `running` leaves the goal through `drop_issue` with `force`, which
     cancels it. Each of its open pull requests is closed with `code_hosts.of(work).close_pull_request`. The
     closing comment goes through `outbound.prepare`: "Closed because {person} moved the goal {title} off
     {repo}." With `finish`, the tasks go on, and their issues stay in the goal until their pull requests end.
     A task parked on its pull request (`ready` or `review_unresolved`) waits until the goal is active again:
     the sweep looks at pull requests only for active goals and goals their budget stopped
     (`sweep.swept_goals`), and this save sends an active goal back to planning. So those pull requests are
     looked at again once the person approves the new plan. The page says so.
  7. The route adds `refs` with `add`, the function `POST /v1/goals/{id}/issues` uses, and starts no sweep. That
     route sweeps an active goal at once, and the sweep could make tasks from the old plan before the next step
     plans again. The new plan takes the issues in.
  8. The route works out the plan from the goal as step 4 left it, by the rules `what_happens` uses. When the
     change plans the goal again, the route saves one note (`goal_changes.add`) and starts one run (`apply` in
     `goal_changes_apply.py`). The note starts with the person's `text`. A line follows for each other part of
     the change, such as "Repos: removed acme/web-legacy, added acme/web-app.", "Label: now auth-work." and
     "Issues added: acme/web-app#12, acme/web-app#14."
- **The answer** is the goal as its read serves it, with two more keys:
  - `said`: why no planning run started, when none did (`goal_changes_apply.unstarted`). It also says what happened
    to an issue another goal held, as adding issues says now.
  - `done`: `tasks_canceled`, `pull_requests_closed`, `issues_closed` and `errors`. `errors` has a line for each
    step another system refused: the task service, the code host or the tracker. A refused step leaves the saved
    fields saved. The route logs each as a warning that names the goal.
- **Sending the same change twice is harmless.** The fields already match. The tasks are already canceled.
  `close_pull_request` and the tracker closes skip what is already closed. `goal_changes.add` keeps one copy of a
  note sent again.
- **`PATCH /v1/goals/{id}` stays**, for API callers and for the settings the goal's page still edits in place. It
  gains `adversarial_review`.
- Each step records the events it records today: `goal_changed`, `issue_dropped`, `goal_change_asked`, and the
  task service's own. There is no new event type.

Paths: src/meta_harness/planner, tests/planner

## Tests

The task service, the code host and the tracker are fakes.

- A change that `what_happens` refuses saves nothing.
- Removing a repo with started tasks and no `running` is refused with the sentence above.
- `running: cancel` cancels each started task in the removed repo and closes each of its pull requests with the
  comment. `finish` leaves them running and keeps their issues in the goal.
- `close_not_started` closes only the issues the goal created, including those with no task, whose rows the save
  deletes. Each comment says the person moved the goal off the repo, not that the goal was canceled. The others
  stay open.
- A `blocked` task in a removed repo is canceled and its issue leaves the goal, as a `queued` one does.
- `finish` on an active goal that plans again keeps its `ready` tasks, and the goal goes back to planning.
- Adding issues to an active goal starts no sweep, so no task is made from the old plan.
- A new budget on a goal its budget stopped runs `budget_api.changed`, and the goal goes back to work before the
  save decides whether to plan again.
- New repos, a new label, added issues and a described change saved together start one planning run, with one
  note that holds each part.
- A change to the budget and priority alone saves them and starts no run.
- The same change sent twice cancels, closes and notes nothing twice.
- A task service failure after the fields are saved leaves them saved and adds a line to `done.errors`.
- A request that names the tracker or the source is refused.
