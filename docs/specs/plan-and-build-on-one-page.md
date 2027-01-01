# An issue's plan and its build show on one task page

## Why

Muxxy plans an issue in one task and builds it in another. A person who follows one piece of work meets that split
everywhere:

- **A click on an issue in planning opens no task.** The card opens a panel titled "VL-1 has no task yet"
  (`console/src/features/goals/IssueOpens.tsx`). Its planning run is a task, so the title is wrong.
- **The plan and the build are two pages with two diagrams.** The planning run has its own page, "Planner task". The
  build has another. The only way from the build to its plan is a row in the folded details, "Planned by: Its planning
  run" (`console/src/features/tasks/TaskPage.tsx`).
- **The goal's Board shows the same work twice.** A card for the run sits beside the cards of the issues it plans.

## What we want

- **A click on an issue opens a task page from the moment its planning starts.** At first it shows one lane, the
  Planner's.
- **The Builder gets its own lane on the same page.** It opens under the Planner's when the build is queued.
- **Nobody opens a second page to see an issue's plan.**

The planning run is already a task, with events, a page and a spend limit. So this makes no new kind of task, no new
status and no new table. It finds the runs that planned an issue, and draws one page from them and the build.

Words used below:

- A **planning run** is the task of type `plan` that `planning.start` makes, or the review of its plan
  (`kinds.PLAN_REVIEW`). One run may plan several issues. The review of a goal's document is not one.
- A **build** is the task made for the issue by `sweep.new_task`. Nothing here changes when or how one starts.

## Which runs planned an issue

`planned_by` in `src/meta_harness/planner/plans.py` finds one run for an issue, and only after its plan is approved. A
page needs every run, from the moment the first one starts. The records already hold them:

- The goal names its run under way and the issues that run was given (`plan_task_id` and `plan_issues`).
- Each run that ends saves a version of the plan, even when it failed or was canceled. The version names the run
  (`task_id`), the issues it was given (`issues`) and the issues it created (`created`).

`plans.runs_of(goal_id, ref)` reads those and returns the runs of one issue, oldest first:

- **An issue the goal had already:** each run that was given it. `items` is not read for this. A revised plan
  copies the decisions of the plan before it.
- **An issue a plan created:** the run that wrote the version that created it, and each run before it, back to the
  approved version before that one. The creating version is approved too, so the walk starts there and does not stop on
  it. A version is approved when its `tracked` is not null. False counts: it means the new issues went to Muxxy's own
  tracker.
- **A part of a split issue:** the runs of the issue it came from, then its own.
- **An issue that moved to another goal:** only the runs of the goal that holds it now. A goal's owner may not read
  another goal's runs.

A run that wrote a suggested fix (`suggestions.py`) saves its version only when the fix is applied. It counts from
then.

A waiting plan that takes in an issue its tasks wait on adds that issue to its version's `issues`
(`plan_waits.py`). Its run then counts as given the issue. So a run given one issue can become a run given several,
and a link to one issue's page names the issue.

Each run is followed by the review of the plan it wrote, from `planner.plan_review`. That table keeps the newest
review of each version. An older review of the same version is not shown.

`planned_by` fills `planning_run` on a goal's issues. Its one reader is the task page's "Planned by" row. Both stay
served here, since a console from before this change still reads them during a deploy. Removing them is a later
change.

## One route finds the runs

`GET /v1/goals/{goal_id}/lanes` takes `issue=<ref>` or `run=<task id>`. It lives in a new file,
`src/meta_harness/planner/lanes.py`, and a goal's readers may read it. For an issue it answers:

- `issue`: its ref and title.
- `task_id`: its build, or null. This is the link's task. When the link has none, it is the task of this goal that
  already has the issue's ref, such as one that failed before someone pressed Plan again. The route reads every task
  of the goal to find it, so `tests/planner/test_membership_readers.py` names it as a reader of history.
- `runs`: each run's `task_id`, `kind` (`plan` or `plan_review`), `version`, `started_at`, `ended_at`, and the issues
  it was `given` and has `created`, each with its title and build. `started_at` is when the run's task was made, so
  it counts the time in the queue. `version` is null while the run writes.
- `left`: null, or one sentence that says why the goal no longer has the issue. It is the plan's reason for an issue
  the plan left out. For any other it is the panel's sentence now: "This issue is no longer in this goal."

An issue counts as the goal's when the goal holds it, or held it, or one of its runs was given it. Any other issue
answers 404, and so does a run of another goal.

For a run that was given one issue it gives that issue's answer. For any other run it answers `runs` alone. A plan
review answers as the run it reviewed.

The route is closed to voice, and names the `task` kind as what answers in its place (`spoken.Unspoken`).
`tests/test_spoken_routes.py` asks that of every GET.

The console describes the read once in `api.ts`. Changes of kind `plan`, `goal`, `task`, `issue` and `needs` put it
out of date, so an open page follows a plan into its build with no reload. `issue` is there because `left` and the
build come from the issue's link. What moves the issue next is not in this answer:
the page reads it from the issue's own row in `GET /v1/goals/{goal_id}/issues`, as the Board does. So the card and the
page always agree.

## What a click opens

`board.opens` decides it, for the Board, the Table and every other place that opens an issue:

| The issue | Opens |
|---|---|
| Was split | The panel with its parts, as now |
| Has a build, or an earlier one in this goal | `/tasks/<build>` |
| Has no build, and a run planned it or is planning it | `/tasks/<run>?issue=<ref>`, from the newest run |
| Has none of these | The panel, titled "VL-1 has not started", with what it waits for |

The third row keeps the kind `waiting` and its `run` field. Today `run` is set only while the goal is planning. It
becomes the newest of `runs_of`, so it stays after approval, while the issue waits for its build.

A link straight to an issue, as Activity has, still opens the panel. Its "Open task" link goes where the card goes.

The address of a planning run keeps working everywhere it is used now: notices, needs, the goal's Spend tab and old
links. What its page shows depends on what the run was given:

- **One issue, or an address with `issue=`:** that issue's page.
- **Several issues:** the Planner's lane, titled "Plan for 2 issues", with a link to each issue's page.
- **No issue, for a goal typed as a description:** the Planner's lane, titled "Plan for" and the goal's name. Once
  approved, it links each issue it created.

An issue's page is the same from its run's address and from its build's. When a build arrives, the page adds its lane
and keeps the address. Every link and tab on the page keeps `issue` in the address, since each one writes the whole
query now.

## The page

**The page follows the task in its last lane.** That is the planning run while an issue is planned, the first time or
again. It is the build once one is queued. The title is the issue's. The status panel, the questions, the steering and
the newest step are that task's. So an earlier failed build offers no Retry here while its issue is planned again.

**The build's parts show the build's whenever there is one.** Those are Attempts, Changes, Checks and Reviews, and
these rows of the details: repo, pull request, acceptance checks, runs and spend. Before a build, the details show
the run's.

**Each part of the page reads the right events.** The page loads and streams events for the build and its runs
together. Only the lanes and the Terminal read all of them. Everything else reads the events of its own task. Without
this rule, a run that ends would mark a waiting issue Closed, and its cost would join the build's.

**A task that joins an open page brings its whole story.** When a run or a build appears, the page reads its steps by
type, as it does for a task it opens. It drops an event only when it holds that event already. Today it drops any
event older than the newest it has seen, which would lose the first steps of a task that joins.

**The badge is the card's.** While the last lane is the Planner's, it is the `shown` of the issue's row: Planning,
Needs you, Paused or what else the Board says. When the row names no status, the badge is left out and the row's
sentence stands alone. While the last lane is the Builder's, it is the build's status, as now. A run's page with
several issues or none shows the run's own status.

**A need shows with its button** when it asks about the issue, its build or one of its runs.

**Stop planning** is the run's Cancel, with its own name and words while the run works: "This stops the planning run.
It also plans VL-2 and VL-3, so they stop too. Muxxy keeps what the run drafted." While a plan review works, its
Cancel stays as it is.

**An issue that is not built** keeps its page. A split issue links its parts. One that left the goal shows `left`. One
closed on its tracker shows its row's sentence.

### The lanes

A new file, `console/src/features/tasks/lanes.ts`, turns the runs and the events into lanes. `steps()` and `rows()` in
`path.ts` draw what is inside each one, unchanged.

```text
 Planner   done   48 s   $0.64
 Waiting      Run                  Pull request    Review          Outcome
 [Queued]---->[Planning run]-------------------------------------->[Plan saved]
                                                                       |
     +------------------------- the builder starts --------------------+
     v
 Builder   in review   21 min   $3.67
 Waiting      Run                  Pull request    Review          Outcome
 [Queued]---->[Task run]---------->[PR opened]---->[Review 1]
```

- **A lane is a worker:** the Planner or the Builder. Each has the five columns the diagram has now.
- **A lane holds its own loops.** Muxxy saves a plan before it reviews it. So the review starts a new row in the
  Planner's lane, and a plan sent back starts another. A fix round does the same in the Builder's.
- **A new lane opens when the work changes hands.** An issue planned again after a build gets a second Planner's lane
  at the bottom, then a second Builder's. Time always runs down the page.
- **One build may fill several Builder's lanes.** A build that is made over keeps its id (`renew` and `reopen` in
  `src/meta_harness/tasks/store.py`). So `lanes.ts` cuts that one task's steps at the start of each later planning
  run, and each Builder's lane holds the steps between two cuts.
- **The Builder's lane opens when the build is queued**, since its first column is Waiting.
- **The header** has the worker's name and icon, where it stands, its time and its cost. The time and the cost are
  those of the lane's own steps (`totals()` in `path.ts`). It is a button that folds the lane. The Planner has the
  sitemap icon in grape. The Builder has the play icon in violet.
- **"Plan saved" opens the plan in place:** its summary, its gaps and what follows after it ships. The drafted tasks
  show there too, as `PlanningBoard.tsx` draws them now.
- **A plan that waits for a person** ends its lane with an open step in the Outcome column. The step has the sentence
  and the button from the issue's row.

The Steps view shows the same lanes as two headed lists, in the same order.

### On a phone

Under 48em, where the diagram stacks its steps now:

- Lanes stack at full width. Nothing scrolls sideways at 390 px.
- A lane's header sticks to the top of the screen while its steps pass under it.
- The Planner's lane is folded to its one header line when the page opens with a Builder's lane. On a wider screen it
  stays open.
- On a page left open, the Planner's lane folds as the Builder's opens. It stays as it is if the reader has scrolled
  or pressed anything, since a fold would move the text they are reading.
- A reader's own fold or unfold stands for as long as the page is open.
- The whole header is the button, and it is at least 44 px tall.

### Time and money

- The clock starts when the first planning run starts. It names each part: "Planning 48 s, waiting 5 min, building 21
  min". Waiting is the time from the end of the Planner's lane to the start of the Builder's.
- The task's cost is the build's, as in every list. Planning shows beside it, and the two are never added: "Planning
  $0.64. Building $3.67."
- A run that plans several issues says so wherever its cost shows here: "$0.71, shared by 2 issues". The number is the
  issues its plan builds: those it keeps and those it creates. Before approval, it is the issues the run was given.
- The Spend tab lists each planning run above the build's report, from `api.taskSpend`.

## What changes elsewhere

| Where | Now | After |
|---|---|---|
| Board card of an issue in planning | Opens a panel | Opens the issue's page |
| Panel for an issue with no run | "VL-1 has no task yet" | "VL-1 has not started" |
| Panel for a split issue's parts | "(no task yet)" | Each part links where its card goes, or says "(not started)" |
| Panel's link "Open its planning run" | Opens the run | "Open task", where the card goes |
| Board card of the run (`board.own_tasks`) | One for each run | Only for a run that was given no issue, or an issue the goal has no link for yet |
| A need about a run (`actions.asks_about`) | Marks the run's card | Marks the card of each issue the run was given too |
| The live line while a run plans issues | On the run's Board card | On each issue's page, in the Planner's lane. A run's card that stays keeps it |
| Task page, "Planned by: Its planning run" | A row in the details | Gone |
| Task page, titles "Planner task" and "Plan review task" | On every planning run | Gone; see "What a click opens" |
| Box "Closed: The planning run finished" | On every planning run | Gone; the lane's header says it |
| Plan tab (`GoalPlan.tsx`), "Open the planner task", "The planning run" and "The planning task's run" | Three names for one link | One: "Open the planning run" |
| Plan tab, sentences with "the planner task" (`planner/actions.py`, `planner/plan_api.py`) | "The planner task is writing the plan." | "The planning run is writing the plan.", and the same swap in the others |
| Sentence when an issue in planning is removed (`board.remove_effect`) | "It has no task yet, so nothing is stopped." | "It is not being built, so nothing is stopped." |
| Terminal tab | The build's runs | "Planning run" first, then each run of the build |
| Apps (`edge/connect_progress.py`) | The issue with no task, and the run as its own line | The issue, with its planning run's id. The run's own line follows the Board's rule |

The Board's rule counts a link the goal has or had. So a run's card does not come back when its issue is split or left
out. A label's issue gets its link when its plan is approved or its goal is swept, and the run's card shows until
then.

In the Planner's lane, "Task run" reads "Planning run". "Plan saved as version 52: 0 tasks" reads "Plan saved, version
52. Kept as one change." A plan that split the issue reads "Plan saved, version 52. Split into 3 issues."

## What stays

- Nothing builds without an approved plan. `sweep.new_task` is still the one way a build starts.
- A planning run keeps its own model, its limits and its place in Performance and cost reports.
- Every status, every stage and every count of tasks.
- The Tasks page and its search. They list each planning run and each build as now, so an issue that waits for
  approval can still be found there by its run.
- Old addresses.

## Order of build

Each step ships alone, and each leaves the product working. None stores anything new, so each can be taken back.

1. **The runs.** `runs_of` and the route. No page changes.
2. **The page.** The lanes, the badge, the Steps view, the phone layout, the time and the cost, Terminal and Spend.
   Every build with a plan on record gets its Planner's lane at once.
3. **The doors.** `board.opens`, the titles, Stop planning, and the table above.

## Done when

- A click on an issue's card, from the second its planning run starts, opens a task page. The Planner's lane is
  moving.
- That page, left open, gains a Builder's lane when the build is queued, with no reload and no step missing.
- While the plan waits for approval, the Planner's lane stays, the badge says Needs you, and the page has the button.
- A run for two issues gives two pages. Each shows that run, with its cost marked as shared.
- An issue planned again after a failed build shows three lanes, then four.
- No text in the console says "no task yet", "Planner task", "Plan review task" or "planner task".
- Performance, budgets and every count read the same as before.
- At 390 px the page has no sideways scroll. The Planner's lane is one line when the page opens on a build.

## Tests

- `tests/planner`, for `runs_of`: an issue given to one run, and to one continued, resized, reviewed and revised;
  planned again after a build; created by a plan; a part of a split; moved to another goal. An issue created by a
  plan's third run has all three, with `tracked` true and with it false, and none from the approved plan before. While
  its plan waits for approval it has its run. A later plan that copies its decision adds nothing.
- `tests/planner`, for the route: a run given one issue that it then splits; a run given several, and none; a review;
  an issue left out, removed, closed, and with no link yet; another goal's issue and run; a reader who may not read
  the goal.
- `tests/planner`, for the Board: each row of the table of what a click opens; a run's card after a split; a need
  about a run on the cards of its issues.
- `console/src/features/tasks/lanes.test.ts`: one lane, two lanes, a plan sent back, planned again after a build, a
  shared run, and events out of order.
- `console/src/features/tasks/TaskPage.test.tsx`: a run that ends leaves the issue's badge and cost alone; a build
  that joins shows from its first step; every tab keeps `issue`; an issue planned again follows the new run and offers
  no Retry; Stop planning names the other issues.
- The console's width checks at 390 px, for planning, building and done.
- `tests/edge/test_connect_progress.py`: an issue in planning carries its planning run's page, and a run's own line
  follows the Board's rule.

## Out of scope

- How the planner plans, sizes or splits, and how a plan is approved.
- One stored task for both the plan and the build. A run that plans several issues has no one build to belong to.
- A page for an issue whose planning has not started.
- Splitting a shared run's cost between its issues.
- Lanes for reviews, fixes or the Task Manager.
- Retry on a failed build from the Tasks page, an app or the API while its issue is planned again. It can start the
  build before the new plan is approved, now as before. It needs its own fix, in the check every start passes.
- What Talk with Muxxy says of a planning run.

Paths: src/meta_harness/planner, src/meta_harness/edge/connect_progress.py, console/src/features/tasks,
console/src/features/goals, console/src/terminal.ts, tests/planner, tests/edge
