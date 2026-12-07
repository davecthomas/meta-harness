# No plan, no start

Status: asked for by the owner on 2026-12-07. Not built.

## Requirements

1. A goal starts work only with an approved plan. This is severity 1: on 2026-12-07 a goal with no plan ran a
   task, merged its pull request and deployed it.
2. An issue becomes a task only when its goal's approved plan decided on it.
3. One function makes a goal, one starts it, and one turns an issue into a task. A test fails code that does
   any of them another way.
4. Work that no change to the repository can do never becomes a coding task. Muxxy tells the person the step
   that is theirs, with a button that goes there.
5. System health takes a problem's kind from the code that logged it. A setup problem shows where it is fixed.
   It is never filed as a defect, and no goal starts on it.

## What happened

- The GitHub App lacked "Code scanning alerts: Read-only". The planner's daily read of a repo's alerts logged
  a warning, marked as a setup problem that is fixed in the GitHub App.
- System health read the warning as GitHub failing. As it went on, it became a high defect. System health
  filed an issue for it and started a goal on the issue at YOLO.
- The goal had no plan. Its issue became a coding task at once.
- The task's agent found the real cause. It changed a nearby function and wrote in PR #1165: "The repo in the
  log still needs its grant." The review passed, the pull request merged and deployed, and the goal was met.
- The warning came back a minute after the deploy.

On production that day, 8 of the 34 goals ever started had no plan: all 3 System health goals, and 5 of a
person's goals from 2026-11-18 and 2026-11-19.

## Findings

### Starting work has no common path

| Step | Where it happens | What looks at the plan |
| --- | --- | --- |
| A goal is made | The create route in `planner/service.py`, and `health/goals.py` | The route sets `planned` from the planning setting. System health's maker never sets it, so its goals start `active`. |
| A goal becomes active | `store.create`, resume, reopen, plan approval, the set-aside routes (`aside_api.py`), `base_fix.py`, `budget_api.py` | Resume and plan approval. The others move the goal with no look at its plan. |
| An issue becomes a task | `sweep._take_in_one` and `sweep._retake` | `_take_in_one`, and only for a goal marked `planned` whose plan is approved. |

- `_take_in_one` skips its plan check for an issue that joins later at Assertive and YOLO, for a picked issue,
  and for one included by its status.
- The button **Add to plan** on an issue that joined later runs the issue as it is. No planner sees it.
- The planning setting `goals` has a value, `from_description`, that leaves a goal with existing issues
  unplanned.
- The design says a System health goal is swept "as a goal a person creates". The code plans a person's goal
  and skips this one.

### Nothing can say that code cannot do the work

- The planner decides keep, split or leave_out for each issue a goal has. `leave_out` covers a duplicate, work
  already done, and work that is another goal's.
- The planner's rule about steps only a person can do covers the new tasks it writes. It sends each step to
  the plan's gaps.
- A plan with no tasks cannot be approved.
- The coding run's prompt has no rule for it. A run that changes no file is checked by a second model for one
  thing, whether the work is already done. Any other answer fails the task with "The task's run changed no
  files."

### System health dropped the setup mark

- Since 2026-12-06, `problems.mark` lets the error a log line carries decide before the mark its call gave.
  The alerts warning carries a `CodeHostError`, an `OutsideError`, so its `setup` mark and its `fix_at` are
  dropped. 22 other log calls marked `setup` also pass the error they caught.
- AGENTS.md says an error's kind sets its mark, "so no route, activity or log call decides those again". The
  alerts read decides at its log call, by matching GitHub's text (`alerts_setup`). The code host adapter
  raises one error class for an outage and for a missing grant.
- `health/rules.py` calls an outside failure that goes on a defect. System health files a high defect, and
  with `auto_start` at `high` starts a goal on it.
- With the grant made, the same read found a high alert and could not file its issue: the tracker is Jira,
  and the alerts read names no project. Its log call marks that `outside` (`planner/security_alerts.py`), so
  System health shows a missing setting as an outage.

## Design

### Starting work

The rule: a goal's status is `active` only while its `plan_approved_at` is set.

- **Making a goal.** A new `planner/goals.py` holds `make(work, new)`: what the create route does once it has
  read the request. The route and System health both call it. `NewGoal.planned` goes, and a started goal is
  always `planning`.
- **Starting a goal.** `store.start(conn, goal_id)` moves a goal to `active` when its plan is approved, and to
  `planning` when it has none. Resume, reopen, the set-aside routes, the base fix and the budget check call
  it. `store.update` refuses `active` for a goal with no approved plan, with what to do: "Plan it first."
- **The database.** A check constraint on `planner.goal` refuses the same write from any code. It is added
  `NOT VALID`, so rows from before it stand.
- **Making a task.** `_take_in_one` and `_retake` make their task through one function. It refuses an issue
  whose link has no decision from the approved plan (`planned_at`).
- **An issue that joins later** is planned before it runs, at every level. The planner runs over the new
  issues alone. At Assertive and YOLO Muxxy approves the addition itself, as it approves a plan (`yolo.py`).
  **Add to plan** sends the issue to the planner.
- **The setting.** `planning.goals` goes. A saved value is read and ignored until a later pull request
  removes the key.
- **The scheduler** already holds every task of a goal that is not active, except a planning goal's own plan
  task (`admission._goal_hold`). It is the last check before a task spends, and it stays as it is.
- **Cost.** A System health fix pays for one planning run, at most `planning.max_usd` ($4.00 as shipped),
  inside its goal's budget.

`tests/planner/test_starting_work.py` fails code outside those functions that makes a goal, writes the
status `active`, or makes a task for a goal.

### Work only a person can do

- **The planner's decision.** `leave_out` gains a reason: no change to the repository can do the work. The
  reason starts "Needs a person:" and says the step, as "Already done:" does now.
- **What the person gets.** The issue gets a comment with the step, through `outbound.prepare`. The Plan page
  lists it under **Yours to do**. Needs you gets one item for it, with the step and the buttons **Open the
  issue** and **Done**. It is a new action in `planner/actions.py`.
- **A plan with nothing to build.** A plan whose every issue needs a person is valid. Approving it ends the
  goal as canceled, with that reason shown.
- **System health.** When the plan of a System health goal leaves its issue out for a person, System health
  sets the problem's kind to `setup`, the way a sysadmin's choice of kind is kept (`kind_chosen`). The card
  shows the planner's step. The issue closes with the step as its comment. No goal starts on the problem
  again.
- **The coding run.** The task prompt gains a rule: when no change to the repository can do the task, change
  no file and say the step a person takes. The check of a run that changed nothing gains a verdict for it.
  The task then closes with no pull request, as an already-done task does, and its issue is handled as one
  the plan left for a person.
- **Review** stays as it is. PR #1165 made the main branch better, and the charter says such a change
  merges. The fault was earlier: the task should never have run.

### What a logged problem means

- **A missing grant is a setting error.** Where the GitHub adapter reads GitHub's answer, "The permissions
  requested are not granted to this installation" raises `code_hosts.GrantMissing`, a `SettingError`. It
  names the grant and where it is fixed (`github_app`). Every caller gets it, and `alerts_setup` goes.
- **Where a setting error is fixed.** `SettingError` gains `fix_at`. `problems.fix_at` reads it from the
  error a log line carries, then from the log call.
- **A call's mark beats `outside`.** In `problems.mark`, an error that says only that another system failed
  no longer overrides the mark its log call gave. A code mistake, by its type, still decides first.
- **The other 22 calls.** Each is read once. Where the error it catches can be a missing setting, the code
  that raises the error raises a `SettingError`.
- **A tracker with no project.** The Jira adapter's "no Jira project is named" is raised as a `SettingError`,
  so every caller's log line is a setup problem. Which project the alerts read files in is a missing setting,
  and its own issue.
- **A problem with a place to fix it is a setup problem.** `rules.kind` returns `setup` for a row that has
  `fix_at`.

## Existing data

- The 8 goals that started with no plan are met or canceled. Reopening one sends it to planning.
- Every active goal on production has an approved plan, so the constraint stops nothing that runs.
- The code scanning problem's row has `fix_at`. It turns to `setup` at the first sweep after the deploy.
- The grant was made by hand on 2026-12-07: the GitHub App now reads code scanning and Dependabot alerts.

## Other specs

`watch-a-label.md` says a watching goal has no plan. Under requirement 1 each intake of a watching goal is
planned, as an issue that joins later is.

## Out of scope

- Tasks of no goal: the Task API's own callers and the smoke test.
- The base fix task, which a goal with an approved plan starts for a failing base.
- Moving prompts out of the code: `prompts-in-one-folder.md`.

## Checks

- A store test: a started goal is `planning`; `update` refuses `active` with no approved plan; `start` sends
  such a goal to planning. A database test: the constraint refuses the same write made with plain SQL.
- A System health test: Fix it and an automatic start both make a goal in `planning`, and no task exists
  until its plan is approved.
- A sweep test: an issue with no plan decision makes no task at any level, picked or not. An issue that joins
  a YOLO goal later is planned, then runs.
- A planner test: a plan that leaves an issue out with "Needs a person:" comments on the issue, lists the
  need with its buttons, and makes no task. A plan with only such issues ends its goal.
- A System health test: its goal's plan leaving the issue for a person turns the problem to `setup` and
  closes the issue.
- A run service test: a run that changed nothing and whose check says the work needs a person closes its
  task with no pull request.
- A problems test: a log call marked `setup` that carries an `OutsideError` is marked `setup` and keeps its
  `fix_at`; one that carries a `KeyError` is a defect.
- A code host test: GitHub's "not granted" answer raises `GrantMissing` with its grant and `github_app`.
- `tests/planner/test_starting_work.py`, the rule test above.

## Build order

1. Starting work: the store's rule, the constraint, `goals.make`, System health through it, the rule test.
2. What a logged problem means.
3. The planner's decision, the need, and System health's setup kind.
4. The coding run's rule and the verdict.
