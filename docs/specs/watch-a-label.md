# A goal that watches a label

## Requirements

1. A team labels issues as they come up, such as security or deployment issues in Jira. One goal fixes each of
   them and keeps going until a person stops it.
2. The goal covers every repo its owner can push to. A person can limit it to repos they pick.
3. One watch finds the labeled issues of every watching goal and adds each issue to its goal.
4. Each new issue is planned before it runs, as every issue is. The goal's other work goes on meanwhile.
5. The goal has a budget per month and never passes it.
6. The work each pass does for the goal stays the same size as the goal ages.

## Where things are

- **Finding issues.** Each goal's sweep lists its label once for each of the goal's repos (`sweep.sweep_goal`,
  `Tracker.list_open(repo, label)`), every `MH_PLANNER_SWEEP_SECONDS`. A label goal saved with no repo is refused
  (`planner/service.py`, "Pick its repos").
- **Repos across an account.** A goal planned from a description may name no repo. `repo_pick.pick` then asks a
  model which of the owner's writable repos it needs, from the accounts the owner chose in Settings
  (`reach.offered`). A Jira issue names its repo with a `Repo:` line or a `repo:<name>` label
  (`trackers/jira.py`). One that names none, in a goal with several repos, is held (`no_repo`).
- **No plan, no start.** An issue becomes a task only once the goal's approved plan decided on it
  (`store.plan_covers`, `sweep.new_task`). One that joins later is held (`after_plan`). Muxxy presses Plan again
  itself for a goal that asks nobody (`service.sweep_one`), and any other goal asks its owner.
- **Plan again stops the queue.** It moves the goal to `planning` (`service.plan_again`). Admission then starts
  only its planning task (`scheduler/admission.py`, `_goal_hold`), and the sweep covers only `active` and
  `budget_exhausted` goals (`sweep.swept_goals`). Over thirty checks in the plan steps read the status
  `planning` to decide what a plan does next.
- **Planning that Muxxy starts itself** shares one limit, `max_unasked_usd`, counted from the last run a person
  asked for (`planning_spend.py`).
- **An empty plan** is refused (`plans.problems`), and a label goal with no open issue goes back to not started
  (`service.plan_one`).
- **Met.** The sweep moves a goal to met once every issue it holds is closed (`sweep._complete_if_met`).
- **Reopened.** An issue the goal fixed that opens again stays closed on its link, and nothing runs:
  `sweep._retake` takes up only a canceled task.
- **Budget.** A goal's budget counts everything it ever spent and stops at or below the task policy's
  `max_goal_usd`: $100, at most $1,000. Three readers each add up every task the goal ever had: admission
  (`_goal_spend`), the planner's check (`budget_api.figures`) and the run service's hold
  (`budget_activities._goal_budget`).
- **Closed issues.** Every sweep reads from the tracker each issue the goal holds that has a task, closed ones
  included (`sweep._record_closed`).

## The flow

New goal offers a fourth start, **Watch a label**. The person picks the issue tracker, the label, the autonomy
level and the budget per month. Repositories starts empty, which means every repo they can push to, and they may
pick repos to limit the goal. The label may be one that no issue has yet: the field offers the labels of open
issues and takes any other typed. Start makes the goal active at once, with or without open issues.

From then on Muxxy adds each open issue with the label to the goal, plans it and runs it. The goal's autonomy
decides who approves each plan and whether each fix merges, as for any goal. The goal page says what the goal
watches and what it took in last. **Stop watching** lets the goal finish what it holds and end.

## What changes

### 1. The watch setting

- A new nullable column, `planner.goal.watch`: null for a goal that does not watch, else
  `{"repos": [], "since": "<time>", "stopped_at": null}`. `repos` is the limit, and empty means none.
- `POST /v1/goals` takes `watch` for a goal with a label. Such a goal may name no repo. The goal's own `repos`
  are the repos it has issues in, and the watch adds to them.
- The route refuses a watching goal that has no `max_usd`, one saved while the budget policy is `track`, and one
  whose label another open goal watches in the same Jira project, or in a GitHub account or repo the two share.
  The row rules hide other people's goals from the person who asks, so the route looks for that other goal as
  the deployment (`Work.for_deployment`). The refusal names the other goal only when it is the person's own.
  Another person's goal goes unnamed: "Another person's goal already watches <label> in <place>. An issue goes
  to one goal, so pick another label, or ask an admin."
- Starting a watching goal saves an empty plan, approved by the person who started it, and makes the goal
  active. No planning run starts, and nothing is asked. `plans.py` holds the one function that saves it.
- Its title is "Issues labeled <label>" and its statement "Fix each open issue labeled <label> as it appears."
- `POST /v1/goals/{id}/watch` with `{"on": false}` sets `stopped_at`, and with `{"on": true}` clears it while
  the goal is open, after the same look for another goal that watches the label. A new event type,
  `goal_watch_set`, records each change with who made it.
- A goal's read serves `watch` with `last`: when the goal last took issues in, and which.
- `_complete_if_met` skips a goal that watches. A goal that stopped watching is met once its work ends, with no
  look at its label.
- The sweep of a goal with `watch` reads no label. It takes in what the watch added, as it takes in issues
  added by ref (`sweep._take_in_added`). An issue whose tracker cannot tell its repo works in the repo the watch
  picked for it, which its link holds with `repo_reason`. The sweep holds an issue as `no_repo` only when it has
  neither.

### 2. The label watch

A new repeating pass in the planner, `planner/label_watch.py`, started with
`passes.every("label watch", ...)` every `MH_LABEL_WATCH_SECONDS` (300 seconds, and a bad value falls back to
300). It is the one reader of a watching goal's label. Each turn, for each goal that watches and has not stopped,
oldest watch first, as that goal's work (`Work.for_goal`):

1. **Read.** `Tracker.list_labeled(label, repos)`, new on every adapter, returns the open issues with the label.
   Jira searches the goal's project. GitHub lists the goal's limit of repos. With no limit, it searches the
   accounts of the repos the owner can push to (`reach.offered`) and keeps only the issues in those repos, so an
   issue in a repo the owner cannot push to never reaches the goal. Muxxy's own tracker reads its table.
2. **Route.** By the issue's link (`store.link`):
   - No link, or a link to a goal that has ended: the issue joins this goal.
   - A link to another open goal: it stays that goal's. So an issue with two watched labels joins the goal that
     has watched longest.
   - This goal's link, dropped: a person removed the issue, or a plan left it out (`store.plan_leave_out`). It
     stays out. The watch never sends it through `store.add_refs`, which would clear the plan's decision and
     start another intake for it.
   - This goal's link, closed: the issue was reopened. Its link goes back to open and loses its plan decision,
     so it is planned again. When a plan keeps it, a new Task API call, `reopen`, makes its closed task over from
     the issue's text and sends it back to the queue. `renew` cannot: it takes only a canceled or failed task
     (`tasks/store.py`, `RENEWABLE`). The task keeps its external ref, so its new pull request closes the issue
     again, and its earlier runs and pull request stay in its history.
   - This goal's link, open, with no task and held as `no_repo`: the issue is given a repo again (step 3) when
     there is something new to go on. Either its text now names a repo, or its link has a `repo_reason` for a
     pick that was never used. `store.place_link` saves the repo and lifts the hold. A second pick that names no
     repo clears `repo_reason`, so no model is asked about the issue again until its text names a repo.
3. **Give it a repo.**
   - A GitHub issue is in its own repo.
   - Any other issue names it, as now (`Repo:` line, `repo:<name>` label), among the repos the owner can push
     to, or among the goal's limit.
   - One that names none is given to `repo_pick.place`, which asks a model for one repo. The model gets the
     issue's title and text, the repos the owner can push to, and where the owner's earlier issues of the same
     tracker project did their work: each repo with how many of them became a task there, and the titles of the
     latest (`store.repos_of_earlier`). Earlier issues weigh more than a repo's name or description. The reason
     is kept on the link, in a new nullable column `issue_link.repo_reason`, and shown beside the issue.
   - With no repo picked, or a named repo the owner cannot push to, the issue joins held (`no_repo`), and the
     reason says which. An issue that names a repo outside the goal's limit is left alone.
4. **Add.** The repo joins the goal's `repos` through `change_with` when it is new there. The issue joins
   through `store.add_refs`, with an `issue_added` event from the planner. The goal is then swept at once
   (`sweep_one`).

**At once, then every 5 minutes.** The planner looks at one goal at once (`label_watch.look`) when the goal is
created, when its watch is turned on again, when it resumes, and when its owner presses Check for new issues now,
which waits for the look and then sweeps. A goal is looked at by one look at a time. Beside those, the pass looks
at every watching goal every 5 minutes. The watch only looks for new issues. A fix takes tens of minutes, so a
few minutes more before one starts changes little. The goal's sweep still runs every minute (`MH_PLANNER_SWEEP_SECONDS`), so the
work a watching goal holds moves on as fast as any goal's. One turn makes one Jira search for each watching goal in
Jira, one list call for each repo in a goal's limit, and one GitHub search for each account of a goal with no limit.
The interval sets how often a turn comes.

**GitHub's search limit.** GitHub allows 30 searches a minute for each user. In a turn the watch starts at most one
GitHub search every 2 seconds, so a turn stays under that limit however many accounts its goals cover. A search
GitHub refuses for its limit waits as long as GitHub's answer says (`retrying.transport()` honors `Retry-After`),
and the turn goes on. Listing a repo's issues is not a search and has no such wait.

Every hold a sweep applies stays as it is: an outsider's issue, a status that is not ready, a copy of earlier
work.

The watch skips a paused goal and takes its issues in after it resumes. A tracker that cannot be read is retried
by its transport. A read that still fails is kept with the goal's sweep errors (`service.swept`), nobody is
asked, and the next turn reads again. One goal's failure never stops the next goal's turn (`passes.part`).

### 3. Intake: new issues are planned while the goal works

An intake is a planning run for an active watching goal. The goal stays `active` throughout, so its queued tasks
start, its sweep runs and its budget is checked as on any other minute. A watching goal never moves to
`planning`.

- **One answer.** A new nullable column, `planner.goal.intake_at`, holds when the goal's open intake started.
  `plan_pass.planning(goal)` is true for a goal whose status is `planning` or that has an open intake. Every plan
  step asks it in place of the status: `plan_pass.waits_on`, the planner's turn for each plan (`plan_turn` and
  the list it goes through), `plan_api.py`, `yolo.py`, `actions.py`, `needs.py`, `updates.py`, `suggestions.py`,
  `plan_view.py` and `plan_review.py`. The `planning` flag the goal's read serves comes from it too. A test
  fails one of those modules that compares a goal's status with `planning`.
- **Start.** `service.sweep_one` starts an intake when the sweep of an active watching goal held an issue no
  plan decided on, the goal has no open intake and no planning task, and it is inside its budget. This holds at
  every autonomy level. The run plans the goal's open issues that no plan decided on, through `issues_to_plan`,
  so outsiders' text is withheld as in any plan. It takes at most the planning configuration's `max_issues`,
  oldest first, and works in the repos those issues name. It uses the `plan-goal` prompt as it is.
- **While it waits.** Each issue in it is held (`after_plan`) with the reason "Muxxy is planning it." Issues
  that join while an intake is open go into the next one.
- **The plan.** The run's result is the goal's next plan version. Review, findings and a suggested fix work as
  for any plan. Plan again on a watching goal runs the intake again with the person's note, and moves nothing.
  A plan that leaves out every issue is valid for an intake.
- **Approval.** At YOLO Muxxy takes the plan's recommended step (`yolo.step`). At every other level the owner
  approves it from Needs you or the Plan page. Approving applies the plan (`planning.approve`), clears
  `intake_at` and sweeps the goal. The goal's status does not move.
- **What planning may spend.** An intake's runs are Muxxy's own. `max_unasked_usd` counts from the start of the
  open intake, the hourly limit on runs stays (`planning_spend.runaway`), and every run counts against the
  goal's budget.

### 4. A budget per month

- A watching goal's `max_usd` is its budget per calendar month, in UTC. Its overage and the cap `max_goal_usd`
  apply to the month.
- `tasks/spend.py` gains the one sum of a goal's counted spend. Admission, the planner's check and the run
  service's hold read it in place of their own sums. For a watching goal it counts the runs that ended since
  the first of the month, and reads only the tasks that ran since then. For every other goal it counts all of
  them, as now.
- At its blocking line the goal becomes `budget_exhausted`, as any goal does. Nothing starts, issues still
  join and wait, and Needs you offers to raise the budget or stop watching. The first check of a new month
  finds the line above the spend and makes the goal active.
- Every place that shows the budget of a watching goal says "per month" and shows the month's spend.

### 5. Passes that stay small

- A sweep of a watching goal reads from the tracker only the issues that are open or whose task has not ended.
  A closed issue whose task ended is refreshed by the hourly follow-up (`sweep.follow_up_goal`), as a met
  goal's issues are.
- The budget sum reads the month's tasks (part 4), and an intake reads its own issues and repos (part 3).

### 6. Console

- **New goal.** Its first panel offers Watch a label beside the three starts it has. Panel 2 asks for the
  issue tracker, and Repositories is optional, with the placeholder "Every repo you can push to". Panel 3 asks
  for the label, picked from the tracker's labels. Panel 4 asks for autonomy and the budget, labeled "per
  month", which is required.
- **Goal page.** One line says what the goal watches, in which repos, and what it took in last, with Stop
  watching. A goal that stopped shows Watch again while it is open. An active watching goal with no open issue
  says "Watching <label>. No open issues."
- **Plans.** The pages that show a plan's state read the `planning` flag the server sends, so an intake shows
  its plan and its ask as any plan does while the goal's tasks run.
- **Help** says what a watching goal does.

## Out of scope

- Taking issues in only at a set time of day.
- A query beyond one label, such as a label and a priority.
- One goal that watches two trackers or two Jira projects.

## Build order

1. **The watch setting** (part 1): the column, the routes, the event, the empty first plan, never met.
2. **The label watch** (part 2): `list_labeled` on each adapter, the pass, routing, repos, reopened issues.
3. **One answer for a plan in the making** (part 3, "One answer"): `plan_pass.planning` everywhere, with
   `intake_at` always null. Nothing a person sees changes.
4. **Intake** (the rest of part 3).
5. **A budget per month** (part 4).
6. **Passes that stay small** (part 5).
7. **Console** (part 6).

Steps 4 to 6 need step 1. Step 4 also needs steps 2 and 3. Step 7 comes last, so no one can make a watching
goal before it works.

## Planning it

Plan one task for each step. Split a step only where its parts share no files: step 2 may split by adapter
once the pass exists. Step 3 changes many files and no behavior, so it is one task, and its test is the one
that fails a plan step that reads the status.

## Checks

- A watching goal with no open issue starts active with an empty approved plan, and no planning task starts. A
  goal that does not watch still gets "The plan has no tasks".
- A watching goal with no repo saves. One with no budget, one under the `track` policy and one whose label and
  scope another open goal watches are each refused.
- When another person's goal watches the label, the refusal comes, and it names no goal. When the person's own
  goal does, the refusal names it.
- A watching goal with every issue closed stays active through a sweep. After Stop watching it is met once its
  work ends, and it takes in no issue labeled later.
- The watch adds a labeled issue to its goal once, leaves one another open goal holds, and leaves one a person
  removed.
- An issue a plan left out stays out while it is open and labeled: no second intake starts for it.
- With no limit of repos, a GitHub issue in a repo the owner cannot push to never reaches the goal.
- An issue with two watched labels joins the goal that has watched longer.
- A Jira issue that names a repo gets it. One that names none gets the picked repo and its reason. One with no
  pick is held as `no_repo`. The goal's `repos` gain a new repo with a `goal_changed` event.
- An issue outside the goal's limit of repos is left alone.
- A reopened issue the goal fixed is planned again. Once a plan keeps it, `reopen` puts its closed task back in
  the queue with the same external ref, and its earlier pull request stays in its history.
- A tracker that cannot be read leaves the goal as it was, with the reason among its sweep errors, and the next
  turn reads again.
- An issue that joins an active watching goal starts an intake with no press, at Standard and at YOLO. The goal
  stays `active`, and a queued task of the goal is admitted while the intake's plan waits.
- At Standard the intake's plan waits in Needs you. At YOLO Muxxy approves it. After approval the issue becomes
  a task.
- Two issues that join while an intake is open go into one later intake.
- An intake's planning run is given the new issues and their repos only.
- An intake whose plan leaves out every issue can be approved.
- A watching goal's unasked planning spend counts from its open intake.
- The test of plan steps fails a module that compares a goal's status with `planning`.
- A watching goal's counted spend leaves out a run that ended last month. A goal stopped by its budget is
  active after the first check of the next month. A goal that does not watch counts every run.
- Admission, the planner's check and the run service's hold return the same spend for one goal.
- A sweep of a watching goal with 500 closed issues whose tasks ended reads none of them from the tracker.
- The label watch runs every 300 seconds, and a bad `MH_LABEL_WATCH_SECONDS` falls back to 300 with an error
  that names it.
- A turn whose goals cover 40 GitHub accounts starts its 40 searches at least 2 seconds apart.
- `goal_watch_set` is in `tests/events/registered_schemas.json`.
- Console: New goal offers Watch a label, saves with Repositories empty, and requires the budget. The goal
  page shows the watch line, Stop watching turns it off, and Watch again turns it on.

Paths: src/meta_harness/planner, src/meta_harness/trackers, src/meta_harness/tasks, tests/tasks,
src/meta_harness/scheduler/admission.py, src/meta_harness/run_service/budget_activities.py,
src/meta_harness/events/types.py, src/meta_harness/environment.py, tests/events/registered_schemas.json,
tests/planner, tests/trackers, tests/scheduler, tests/run_service, console/src/features/goals,
console/src/features/help, docs/technical-design.md
