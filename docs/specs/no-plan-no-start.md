# No plan, no start

Status: asked for by the owner on 2026-12-07. Starting work is built; the rest is not.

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
  a warning that called it a setup problem, fixed in the GitHub App.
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
| An issue becomes a task | `sweep._take_in_one` and `sweep._retake` | `_take_in_one`, and only for a goal whose `planned` flag is set and whose plan is approved. |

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

### System health lost the setup kind

- Since 2026-12-06, `problems.py` takes a problem's kind from the error in a log line before the kind its log
  call names. The alerts warning holds a `CodeHostError`, an `OutsideError`, so its `setup` kind and its
  `fix_at` are lost. 22 other log calls that name `setup` also pass the error they caught.
- That order is right. AGENTS.md says the error's kind decides, "so no route, activity or log call decides
  those again", and it keeps an outage counted as `outside` when a catch-all names `setup`. The fault is at
  the `raise`: the code host adapter raises one error class for an outage and for a missing grant, and the
  alerts read tells them apart by GitHub's text (`alerts_setup`).
- `health/rules.py` calls an outside failure that goes on a defect. System health files a high defect, and
  with `auto_start` at `high` starts a goal on it.
- With the grant made, the same read found a high alert and could not file its issue: the tracker is Jira,
  and the alerts read names no project. The Jira adapter raises that as a `TrackerError`, an outside failure,
  so System health shows a missing setting as an outage.

## Design

### Starting work

The rule: a goal's status is `active` only while its `plan_approved_at` is set.

- **Making a goal.** `planner/goals.py` holds `make`, which makes the goal, sets its level and takes in its
  picked issues, and `announce`, which records it. The route and System health both call them.
  `NewGoal.planned` goes, and a started goal is always `planning`.
- **Starting a goal.** `store.started(goal)` says the status a start leads to: `active` when the plan is
  approved, `planning` when there is none. Resume, reopen and the base fix move the goal there. A set-aside
  retry on a goal with no approved plan is refused. `store.update` refuses `active` for a goal with no
  approved plan, with what to do: "Plan it first."
- **The database.** A check constraint on `planner.goal` refuses the same write from any code. It is added
  `NOT VALID`, so rows from before it stand.
- **Making a task.** `_take_in_one` and `_retake` make their task through `sweep.new_task`. It refuses an
  issue whose link has no decision from the approved plan (`planned_at`), unless it is a part of one that
  has (`store.plan_covers`), and a goal that is not `active`. Run anyway refuses the same issue.
- **An issue that joins later** is planned before it runs, at every level, by Plan again over the issues no
  task has started on. At Assertive and YOLO the sweep presses Plan again itself. YOLO approves the new
  plan as it approves any (`yolo.py`), and an Assertive goal's plan waits for its owner, as its first plan
  did. **Add to plan** goes: the issue's card offers Plan again.
- **Goals from before the rule.** Migration 0089 moves a goal under way with no approved plan to `planning`.
  Its first plan decides on every issue, those with a task too, and a canceled task of one is retaken.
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
  reason starts "Needs a person:" and says the step, as "Already done:" does now. The decision may name where
  the step is done: a settings page (`config:<kind>`) or the GitHub App (`github_app`). Any other place is
  dropped: a plan's words can come from an issue anyone wrote, so an address is never taken from one. A plan
  that names no step cannot be approved.
- **The issue stays the goal's, held.** It is held with the kind `person`, never run, split or decided on again
  by Plan again, so the goal shows it until it is done. Removed and added back, it is planned again from
  nothing. The issue gets a comment with the step once, through `outbound.prepare`.
- **One click.** Needs you gets one item for it (`do_step` in `planner/actions.py`). Its first button opens the
  place the step is done, when the plan named one, else the issue. Its second, **Done**, closes the issue as
  done. An issue closed in its tracker clears the item too, at the next sweep.
- **A plan with nothing to build.** A plan whose every issue needs a person is valid. Approving it ends the
  goal as met once those issues close, and at YOLO Muxxy approves it as it approves any plan: only a safety or
  budget decision waits for a person.
- **System health.** When the plan of the goal started on a System health problem leaves its issue for a
  person, the problem's kind becomes `setup`, kept as a sysadmin's choice is (`kind_chosen`, by `planner`), and
  it takes the plan's fix place when it names none. Its card's first button opens that place, and no goal starts
  on it again. A kind a sysadmin chose stands, and a sysadmin may choose again.
- **The coding run.** The task prompt (`repo-task-v6`) gains a rule: when no change to the repository can do
  the task, change no file and end with a line that starts "Needs a person:" and says the step. The check of a
  run that changed nothing (`already-done-v2`) confirms it with one blocking finding that starts with that line,
  and the task waits for a person only when every blocking finding is such a step.
  The task closes with no pull request, as an already-done task does (outcome `needs_person`). The planner holds
  its issue for a person as it holds one the plan left for them, lets the task go, moves the issue back to
  to-do, and never tells the tracker it is done.
- **Review** stays as it is. PR #1165 made the main branch better, and the charter says such a change
  merges. The fault was earlier: the task should never have run.

### What a logged problem means

Each fix is where the error is raised. `problems.py` keeps its order: the error's kind decides, and a log
call's own kind applies only to a line with no error in it.

- **A missing grant is a setting error.** Where the GitHub adapter reads the App's failure, "The permissions
  requested are not granted to this installation" raises `code_hosts.GrantMissing`, a `SettingError` that
  names the permission and where it is fixed (`github_app`). It is a `CodeHostError` too, so every catch of
  a code host failure goes on past it: the alerts read logs it and reads the other alert kind and the other
  repos. `alerts_setup` goes.
- **Where a setting error is fixed.** `SettingError` gains `fix_at`. `problems.fix_at` reads it from the
  error in a log line, then from the log call.
- **The other 22 calls.** Each is read once. Where the error it catches can be a missing setting, the code
  that raises the error raises a `SettingError`. Besides the tracker's, that is a billing export with no table
  yet (`costs.cloud_source.NoExportTable`). The rest catch a setting error already, a person's error, or any
  error, whose own kind decides.
- **A tracker setting.** The Jira adapter raises "no Jira project is named", a pick-up status the workflow
  cannot reach and an assignee Jira cannot assign as `trackers.TrackerSettingError`, a `SettingError` that
  is a `TrackerError` too. Every handler that catches `TrackerError` goes on past it as it does now:
  `security_alerts.file_for` files the other alerts. Which project the alerts read files in is a missing
  setting, and its own issue.
- **A setup problem stays setup.** `rules.kind` already never turns a `setup` problem that goes on into a
  defect, and it does not read `fix_at`: a row keeps the `fix_at` it was once given (`COALESCE` in
  `health/store.py`), and a later line with a code mistake in it is still a defect.

## Existing data

- The 8 goals that started with no plan are met or canceled. Reopening one sends it to planning.
- Every active goal on production has an approved plan, so the constraint stops nothing that runs.
- The code scanning problem is set to `setup` once, through System health's choice of kind (`kind_chosen`),
  as a sysadmin sets one.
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
- A problems test: a line with `GrantMissing` in it is `setup` with `fix_at` `github_app`. A line whose
  call names `setup` and that holds an `OutsideError` is `outside`. One that holds a `KeyError` is a
  defect.
- A code host test: GitHub's "not granted" answer raises `GrantMissing` with its grant and `github_app`.
- An alerts test: a repo with no grant logs a setup problem, and the read goes on to the other alert kind and
  the other repos. A Jira goal with no project logs a setup problem and files the other alerts.
- A rules test: a problem with `fix_at` whose later line holds a code mistake is a defect.
- `tests/planner/test_starting_work.py`, the rule test above.

## Build order

1. Starting work: the store's rule, the constraint, `goals.make`, System health through it, the rule test.
2. What a logged problem means.
3. The planner's decision, the need, and System health's setup kind.
4. The coding run's rule and the verdict.
