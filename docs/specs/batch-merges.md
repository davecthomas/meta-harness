# Test ready pull requests together, then merge each one

## Why

Muxxy runs several tasks on one repo at once, and their pull requests get in each other's way when they merge.

Today `merge_pull_request` (`src/meta_harness/code_hosts/github.py`) squash-merges a task's pull request only when
its branch holds the base's newest commit. Otherwise it merges the base into the branch (`_bring_base_in`) and
returns `head_changed`. The task's loop then waits for the new head's checks. It reviews the pull request again
when the base changed lines beside its changes (`same_diff`). Then it tries the merge again. The repo's merge lock
(`merge_lock` in `src/meta_harness/run_service/activities.py`) covers the branch check and the merge, for seconds.
Nothing holds the base while the checks run.

So when several pull requests are ready together, each merge puts every other one behind again. Each goes around
the loop once more: another run of the repo's checks, and sometimes another paid review. With five ready at once,
the fifth to merge runs its checks five times, and the five run them up to fifteen times in all.

This repo showed the cost on December 11, 2026. Under the one-at-a-time rule, a pull request that changed more than
the console needed about 16 minutes of checks after Muxxy merged main into it. The zero-cost end-to-end check took 12
to 17 minutes, and the control plane tests 6 to 14. Merges topped out near three an hour. Three flaky tests each
turned the checks red that day, and each rerun cost about 15 minutes.

That day we switched to a batch run by hand. Draft PR #1416 held five pull requests merged together on one branch,
and the checks ran once on it. It passed every check. Its five members then merged one after another, and main's
tree matched the batch's tree exactly.

## What we want

1. When two or more of a repo's pull requests are ready to merge, the repo's checks run once on all of them
   together.
2. On green, each pull request merges on its own, in order, as its own squash commit with its task's `Version:`
   line and provenance trailers. Nothing else Muxxy merges lands between them.
3. After the last merge, the base holds exactly the tree the checks passed.
4. A pull request that conflicts with the others, or breaks the combination, leaves the batch and goes back to its
   task. The others still merge.
5. A batch calls no model: no new review and no spend.
6. Each task learns that its pull request merged the way it does now.
7. A base that requires up-to-date branches, or uses GitHub's merge queue, still merges correctly.
8. Batches ship off. An admin turns them on for the deployment, and can turn them off for one repo.

## Where things are

- **The merge step.** `RunTask._merge` (`run_service/workflows.py`) reads `auto_merge` (`goal_auto_merge`), waits
  while the base fails its checks (`_wait_for_base`), and runs the security review a held path needs. Then it calls
  the `merge_pr` activity.
- **`merge_pr`** (`run_service/activities.py`) takes `merge_lock(repo)`, a Postgres advisory lock it waits for up to
  `MERGE_LOCK_WAIT_SECONDS` (40). It holds a change to `HELD_PATHS` for an operator, calls `merge_pull_request` with
  the base, and emits `pull_request_merged`.
- **`merge_pull_request`** (`code_hosts/github.py`), given a base, brings it in when the branch is behind and
  returns `head_changed`. Otherwise it squash-merges at `head_sha`, with the `Version:` line and provenance
  trailers. With no base, it merges without reading the base.
- **`bring_base_in` and `_bring_base_in`** use GitHub's merges endpoint, so the merge commit's message has
  trailers. The `bring_base` activity (`run_service/base_activities.py`) calls it before a review.
- **Whether a review stands.** `same_diff` and `moved_files` compare the pull request's own change before and
  after the base came in.
- **After the merge.** `_after_merge` and `wait_merge_checks` watch the merge commit's checks, deploys included.
  Muxxy judges a failed or canceled check by the same check on the base's newest commit that holds the merge
  (`_merge_runs`). The Checks tab does the same (`planner/merge_checks.py`).
- **The base's failures.** `base_failures.of_head` says which failed checks the base has too.
- **The base's rules.** `required_checks` reads branch protection and rulesets.
- **Who merges.** At `full` and `yolo` a goal's `auto_merge` is on, and Muxxy merges by itself. At `ask` and
  `standard` a clean pull request waits for a person's Merge (`planner/goals.py`, `planner/store.py`).
- **Path locks.** Tasks whose paths overlap never run together (`scheduler/admission.py`). So pull requests ready
  in one repo rarely change the same files.
- **A pass in the worker.** `run_service/worker.py` already runs one repeating pass (`run-folders`).
- **This repo.** Main has no branch protection and no rulesets (read on December 11, 2026). Nothing on GitHub
  requires an up-to-date branch: the one-at-a-time rule is Muxxy's own. The repo belongs to a user account. Its
  push workflows run each main commit's checks to the end (`control-plane.yml`, `e2e.yml`). The deploy waits for
  them unless the merged tree equals the merged pull request's head tree (`deploy/tested_already.py`).

## The design

### One batch at a time per repo and base

Muxxy keeps a ready list: the pull requests ready to merge into each repo's base. One **batch** at a time holds the
base. While a batch is open, no other Muxxy merge lands on that base. A batch has one to `max_members` pull requests.
The repo's merge lock still covers each merge. The batch holds the base between merges and while its checks run.

### Joining

By the time `_merge` reaches `merge_pr`, it has decided Muxxy may merge. `auto_merge` was on, or an operator or the
Task Manager asked. The base was not failing its checks, and any security review passed. At that point the
workflow calls a new activity, `join_merge`, before `merge_pr`:

- When the branch holds the base's newest commit, nothing waits and no batch is open, the answer is `now`. The task
  calls `merge_pr` as today, which merges at once. Its row keeps a second task from taking `now` in the same seconds.
- Otherwise the task's row goes on the ready list with its head commit, and the task waits its turn.

Every task pull request Muxxy would merge now may join, from any goal. These merge alone, as today:

- A change to a workflow file, or to a file a changed workflow runs: the change `code_hosts.workflow_change` reads
  is not empty. See [Edge cases](#edge-cases).
- A local repo (`code_hosts.is_local`). It runs no checks to share.
- A base whose rules require up-to-date branches. See [Edge cases](#edge-cases).

### Forming a batch

The worker runs a new pass every 15 seconds (`passes.every`, named "merge batches"). For each repo and base with
ready rows and no open batch, it tries the repo's merge lock, and skips the repo while another holds it. It forms a
batch when the oldest row has waited `gather_seconds` (60), or when `max_members` (5) rows wait.

It takes the oldest rows, up to `max_members`, in the order they joined. A fix for a check that a merge broke on the
base (`merge_fix`) goes first. Rows that left an earlier batch go ahead of newer ones. A row that has already left
`leaves` (2) batches forms a batch of one.

Rows that arrive while a batch is open wait for it to end. Then they form the next batch at once, with no gather
wait. So one batch's checks are the next batch's gathering time.

### Building it

The pass builds the batch as the deployment's own work, `Work.for_deployment("merge batch")`, which acts as the
GitHub App.

1. Read the base's newest commit (`branch_head`): the batch's **base commit**.
2. Create the branch `mh-batch/<batch>-<try>` at that commit. Task branches use `mh/`, and code reads that prefix
   (`planner/tracker_progress.py`), so a batch branch stays outside it.
3. Merge each member's head into the branch, in order, through GitHub's merges endpoint, as `_bring_base_in` does.
   Each merge commit ends with the deployment's provenance trailers. The commit after each member is its **step**.
4. A member whose head does not merge in cleanly leaves the batch, and the rest go on. It goes to the front of the
   next batch. If it conflicts there as the first member, the conflict is with the base. Its task then gets
   `conflict`, as today, and a fix run resolves it.
5. Open a draft pull request from the branch into the base (`open_draft`). GitHub merges no draft, so nobody merges
   it by mistake. Its title and body go through `outbound.prepare`.

A build that stops halfway starts over: the pass deletes the half-built branch, which nothing has read yet.

### Testing it

The repo's own checks run on the draft's head, as on any pull request. No model reads it. Each member's own diff was
reviewed. Only the combination is new, and the checks judge it.

Each pass reads the head's checks against the base's rules (`head_checks`, `pending_suites`), as `wait_checks` does:

- A failure the base has too is the base's (`base_failures.of_head`). A batch whose every failure is the base's has
  passed, as a single pull request does.
- Failed GitHub Actions jobs rerun once (`remedies.rerun_checks`) before the batch counts as red.
- A try that has waited `checks_minutes` (120) for its checks ends. Its members go back to the ready list, and each
  leave counts.
- Required checks that never start, and a head with no checks after five minutes, are in
  [Edge cases](#edge-cases).

Each pass also reads each member's pull request (`read_pull_request`). A member whose head moved, or whose pull
request closed or merged, leaves at once. The pass then rebuilds the batch without it, as its next try.

### Merging the members

On green the batch turns to merging, and members merge in batch order. The member whose turn it is gets `go` from
its next `merge_turn` call, with the commit the base must be at and its step's tree. Its workflow reads `auto_merge`
again, since a merge needs it at that moment. Then it calls `merge_pr` with the batch's facts:

1. Under `merge_lock`, the base's newest commit must be the one expected. For the first member that is the batch's
   base commit. After that it is the last member's merge commit.
2. `merge_pull_request` runs with no base, so it brings nothing in. It squash-merges the reviewed head, with the
   task's `Version:` line and provenance trailers as now. One more trailer, `Merge-Batch:`, names the draft.
3. The merge commit's parent must be the expected commit, and its tree must equal the step's tree (`tree_of`).
4. `merge_pr` records the merge on the batch, which passes the turn on. It emits `pull_request_merged` as now.

A member's head never changes in a batch. So each merge is of the commit its review read, and a security review's
digest still matches it.

The merging stops at the first member that does not merge. Its goal turned `auto_merge` off, someone canceled its
task, GitHub refused, its head moved, or the base moved under it. That member's result goes to its own loop, as
today. The batch tested the members after it together with it, so they go back to the ready list ahead of newer
rows. Their leave count stays the same, since the failure was not theirs.

When the last member merges, the pass closes the draft with a comment and deletes its branch (`close_pull_request`).

A tree that differs at step 3 means the merges did not match as Muxxy expected. The pass logs an error marked
`defect`, so System health lists it, and stops the batch. The member that merged stays merged. Its own after-merge
watch reads the base's checks, as for any merge.

### When the checks fail

After the rerun, a red batch finds the member that broke it by testing halves:

- In a batch of one, that member broke it.
- Otherwise the next try tests the first half, rounded up, on the same base commit, as a new branch and draft. The
  draft before it closes with a comment that names the next.
  - If that half passes, it merges. The rest go back to the ready list ahead of newer rows, and form the next batch
    on the new base.
  - If it fails, the search goes on inside that half, and the rest go back to the ready list.
- A batch takes at most `tries` (4) tries after its first. Past them, the members still in it go back to the ready
  list, and each leave counts.

The member found leaves with the names of the failed checks. Its loop brings the base in (`bring_base`), which now
holds the members that merged. Its own checks then fail on its own pull request, and a fix run gets the job's log,
as today. If its own checks pass after all, its review stands when its diff did not move (`same_diff`), and it joins
again. A member that has left `leaves` (2) batches goes in a batch of one from then on. That caps how often one pull
request can hold the others up.

### How each task learns its pull request merged

This does not change. Each member's own workflow calls `merge_pr`, which merges that pull request and emits
`pull_request_merged`. `_after_merge` then waits for the merge commit's checks and deploy. Tracker progress, the
shipped version and the task's close read the same records as before.

### Checks on the base between members

A finding from PR #1416: when its five members merged, each merge commit on main started its own full set of runs.
The commits between the first and the last held the runners, and the last commit's checks waited behind them.
Dependabot pull requests that opened at the same time made the wait longer.

The runs on those commits test nothing new. Once member k+1 merges, commit k is no longer the base's newest. A later
commit holds it, and its tree is a step toward the tree the batch passed. Nothing deploys it alone: this repo's
deploy replaces a waiting deploy with the newest. The batch tested the whole tree and no single step. Muxxy accepts
that, since no step stays the base's newest commit.

To stop paying for them:

- **Muxxy cancels them.** After member k+1 merges, the pass cancels the push runs on commit k that are still queued
  or running (`cancel_runs`). It cancels a run only when the same workflow passed on the batch's head. So a workflow
  that never runs on a pull request, such as a deploy, keeps running. It never cancels a run on the base's newest
  commit. If the batch stops at commit k, that commit is the newest, and its checks run.
  - Permission: the GitHub App's Actions: write grant. The App already asks for it to rerun failed jobs
    (`WRITE_ACTIONS`).
  - What it breaks: a canceled run reads as a failure to anything that judges commit k alone. Muxxy's own readers
    already judge a canceled check by the same check on a newer commit that holds it (`_merge_runs`,
    `planner/merge_checks.py`). A repo's deploy that waits on each commit's checks, as this repo's does, needs a
    change first. It should stop as superseded when a newer commit on main holds its commit. That change is to a
    workflow file, so a person approves it, or a security review at Assertive and YOLO.
- **The repo's checks skip them.** A first job in each push workflow decides whether the rest run. It can skip a
  commit safely only when the commit's tree equals the head of a batch that passed. That is the last member's
  commit. The job finds the batch through the commit's `Merge-Batch:` trailer, as `deploy/tested_already.py` lets
  a deploy skip its wait. It trusts the trailer only as a pointer: it compares the trees and reads the batch's
  checks itself.
  - Why only the last commit: when an in-between commit lands, nobody knows yet whether the batch will finish. If
    it stops there, that commit is the base's newest and needs its checks. A job that waited for the next member
    would hold a runner while it waited.
  - Permission: no new App grant. The job reads with the workflow's own token. It changes the repo's workflow
    files, which a person approves.

The two fit different commits. Muxxy cancels the in-between runs on a repo that turns `cancel_between` on.
Skipping the last commit's checks is the repo's own choice, since its checks say what its owners count as good. Both
are off by default. On this repo, the deploy change merges before `cancel_between` turns on.

### Settings

The task policy's `merge_batches`:

| Setting | Default | What it does |
|---|---|---|
| `on` | `false` | Turns batches on for the deployment |
| `gather_seconds` | 60 | How long the first ready pull request waits for others to join it |
| `max_members` | 5 | The most pull requests in one batch |
| `checks_minutes` | 120 | How long one try waits for its checks |
| `tries` | 4 | Tries a red batch may take to find the member that broke it |
| `leaves` | 2 | How often a pull request may leave a batch before it goes alone |

A repo's registry entry (`Repo` in `planner/repos.py`) adds `merge_batches`, `false` to turn batches off for that
repo, and `cancel_between`, `false` by default. A bad value falls back to its default through `fallback.py`, and the
service logs an error that names it. `on` falls back to `false`, which is today's path.

## Why not merge the batch's pull request and close the members

- A task ends when its own pull request merges. Closing one without a merge cancels its task. Each member would read
  as dropped work on its goal, in Needs you and in its tracker.
- Each merge commit has its task's `Version:` line and provenance trailers. One combined commit gives one version
  bump and one author for many changes. The shipped version (`planner/shipped.py`) would find one merge for many
  tasks.
- Revert and blame work per change only when each change has its own commit. A pull request's closing link
  (`Closes #N`) acts only when that pull request merges.
- A held path in any member would hold the combined pull request. It would need an operator's Merge or a new
  security review that reads every member's change again.

## Edge cases

**A base that requires up-to-date branches.** Muxxy reads the base's rules with a new `merge_rules`: branch
protection's `strict` flag, the rulesets' `strict_required_status_checks_policy`, and a `merge_queue` rule. On such
a base, member two cannot merge once member one has. GitHub wants its branch brought up to date first, and its
required checks to pass again on the new head. A batch saves nothing there.

- With GitHub's merge queue on for the base, Muxxy adds the pull request to the queue at its reviewed head where it
  would merge (`enqueue`, through the `enqueuePullRequest` mutation). Then it waits for GitHub to merge it. GitHub's
  queue does the batching, with the repo's `merge_group` checks. Muxxy's own batches stand aside on that base. Today
  Muxxy merges directly and never uses the queue.
- With no merge queue, Muxxy takes today's path on that base: it brings the base in and checks again, one pull
  request at a time.

**A member's head changes while its batch runs.** A person pushed to its branch, for example. The pass sees the new
head, the member leaves, and the pass rebuilds the batch without it. If the batch is already merging, GitHub
refuses the merge at the old head (`head_changed`), and the merging stops there. The member's loop takes the new
head through checks and review, as now.

**A member that changes a workflow file.** It never joins a batch. Building the batch would push its workflow change
to a new branch outside `GitHub.publish`, which pushes only the exact change a person or a security review approved.
GitHub would also run the changed workflow there, with the repo's secrets, and the App would need Workflows: write
for the push. So it merges alone on today's path. The same holds for a change to a file a changed workflow runs.

**Held paths.** A member that changes a held path joins only after an operator's Merge or a passed security review,
as today. `merge_pr` checks again at its turn.

**A person merges into the base mid-batch.** While a try runs, the pass sees the base move and rebuilds on the new
base. That costs one more run of the checks and does not count as a try. While members merge, the next member finds
the base moved, and the merging stops there. The members before it stay merged. GitHub's merge takes no expected
base commit, so a person's merge in the same second can still slip in, as it can today. The parent check at step 3
names it, and the base's own checks after the merge catch what it breaks.

**A person closes the draft.** Muxxy takes that to mean the person wants these merged one at a time. The batch ends,
and its members merge alone. A person who marks the draft ready and merges it puts every member's work on the base in
one commit with no `Version:` line. Muxxy then closes each member's pull request with a comment that names the
draft, and each task closes with that reason. The draft's body asks people not to merge it.

**Deploys on every merge.** Each member's merge starts the base's push workflows, deploys included. On this repo one
deploy runs at a time, and the newest merge replaces any deploy still waiting. So a batch of five starts at most two
deploys: the first commit's and the last's. A replaced deploy reads as canceled on its commit. A member's
after-merge watch judges it by the newer commit that holds it (`_merge_runs`), so each member reads Live once the
last commit deploys.

This repo's deploy compares the merged tree with the merged pull request's head tree. A member's tree never equals
its own head's, so every deploy waits for main's checks. With the `Merge-Batch:` trailer, `tested_already.py` can
compare with the batch's head instead. The last member's commit has the batch's tree, so its deploy can skip that
wait.

**Text on GitHub.** The draft's title and body, and each closing comment, go through `outbound.prepare` with a
GitHub `Context`, as fixed text from this code, for engineers. The strings pass speak-simply and no-ai-slop2 before
they merge (`tests/outbound/test_fixed_strings.py`). The body lists each member's pull request. It says the checks
run there once for all of them, and that Muxxy merges each member on its own and then closes the draft. It asks
people not to merge it. It names no task or goal, since one batch can hold several owners' work.

**Spend.** Nothing in a batch calls a model. A batch makes no `ai.ask` call, holds no spend limit and needs no
payer. Its work is `Work.for_deployment("merge batch")`. A test fails a batch module that imports the model client.
The checks run on the repo owner's GitHub Actions minutes, as every task pull request's checks do. A batch of N that
passes runs them once, where today's loop runs them up to N(N+1)/2 times. Each extra try of a red batch costs one
more run.

**Temporal.** The workflow's new steps go behind `workflow.patched("merge-batches")`: `join_merge`, the wait for
`merge_turn`, and the second read of `auto_merge`. A workflow from before the patch merges as now. If it merges into
a base a batch holds, the batch sees the base move and rebuilds. Record a history of the new path and keep the old
ones (`tests/run_service/test_replay.py`). The batch itself is no workflow. Its state is in Postgres, and the pass
moves it on.

A waiting member asks `merge_turn` every 30 seconds, and every 10 once its batch is merging. The answer says when to
ask next, so a replay reads that from the history. The deadlines bound the wait, so a member's history stays far
below Temporal's event limit.

**Restarts and deploys of Muxxy.** A batch's state is in two tables, and each step can run twice without harm. A
build starts over on a fresh branch. `open_draft` returns the draft already open for its branch. A merge asked again
finds it already merged (`_merged`). When a deploy restarts the worker mid-step, the next pass goes on from the row.

**GitHub Actions down.** A try whose checks wait on Actions waits for it and asks nobody. Its deadline does not run
(`outside.py`). Members' status says the batch waits for GitHub Actions. When Actions is back, the checks run again,
and the try counts once.

**No checks on the batch.** A repo whose checks skip draft pull requests, or branches like `mh-batch/`, runs none
on the batch. After five minutes with no check and none pending, the batch ends, and its members merge on today's
path. Muxxy forms no batch on that repo and base until an admin changes its registry entry. It logs a setting error
(`CodeHostSettingError`), which System health shows with the fix: run the checks on draft pull requests, or turn
batches off for the repo. A repo whose pull requests run no checks at all gets no batches either.

**Task slots.** A waiting member keeps its task slot and its path locks, as it does today while its checks run
again. The gather time, the batch ahead of it and its own try's deadline bound the wait.

**The kill switch.** `stop` cancels running tasks, members included. A canceled member leaves, and the pass
rebuilds the batch without it, or stops the merging there. `drain` changes nothing: running tasks still merge
through batches.

## What people see

- **The task's status.** New kinds in `said.py` `KINDS`, so the card, `TaskList`, the tracker post and the status
  event all say the same words. The facts hold the draft's number, how many others are in the batch, and the try.
  The status names the others by pull request number only, since the reader may not see their tasks. For example:
  - `merge_waiting`: `The review of {pr} passed.` and `It waits its turn to merge into {base}.`
  - `merge_batch_testing`: `{Pr} is tested with {others} other pull requests in {batch}.` and
    `Each merges on its own once the checks pass.`
  - `merge_batch_left`: `{Pr} left its merge batch: {why}.` and what comes next.
- **The task's path.** A step for the batch, from the `merge_batch` events: which pull requests it ran with,
  in which draft, and how it ended (`console/src/features/tasks/path.ts`).
- **The Repos page.** Repo health (`planner/repo_health.py`) serves each repo's open batch: its members, its draft,
  its try and when it started. It reads the table and decides nothing.
- **Needs you.** Nothing new, and no new action in `planner/actions.py`. A batch never needs a person: a failure
  goes back to its member's own loop, an outage waits, and a bad setting is System health's. A member whose loop
  stops later gets its usual need.
- **The Task Manager.** It leaves a member in a batch alone, since the task is running and the batch's deadline
  ends the wait. The new kinds go in `supervisor/rules.py` as waits that end by themselves (`ENDS_ITSELF`), which
  `tests/test_principles.py` reads.
- **System health.** A tree that differs (a defect), a repo whose batches get no checks (a setting), and a grant the
  App lacks to create the branch (`GrantMissing`, as today). An Actions outage shows as it does now. Warning and
  error messages keep their words once merged (`problems.signature`).
- **Events.** One new type, `merge_batch` v1, emitted for each member at each step. It holds the batch, the repo
  and base, the draft's number, the step, the try, the members' pull requests, and why a member left or the batch
  ended. Each event names the member's task, so the row rules show each owner their own.

## Principles it serves

- **Principle 1, merged work:** more merges an hour from the same checks.
- **Principle 2, a pull request merges when main is better with it:** each member passed its own review and checks,
  and the batch checks the combination before any member merges.
- **Principle 3, progress is kept:** a member's head never changes, so each merge is of the reviewed commit. No
  merge sends another pull request around the loop.
- **Principle 4, the obvious next step:** forming a batch, rerunning a flaky job and finding the member that broke
  it ask nobody.
- **Principle 5, no step repeats without limit:** `tries` caps a batch, and `leaves` caps a pull request.
- **Principle 7, every decision shown:** the status kinds and `merge_batch` events.
- **Principle 9, spend:** a batch spends nothing.
- **Principle 11, the repo's own checks and deploy:** they judge the batch, and Muxxy runs them once for many pull
  requests. It keeps a base's up-to-date rule and GitHub's merge queue. Whether to skip the last commit's checks is
  the repo's choice.
- **Principle 12, outside stops wait:** an Actions outage stops a try's clock and asks nobody.
- **Principle 13, a deploy disrupts no work:** state in Postgres, steps safe to repeat, and the workflow change behind
  a patch.
- **The friction rule "Keep up with the base":** one test of the combined tree replaces bringing the base into
  each pull request again and again.

## Risks

- **Nobody reviews the combination.** Today Muxxy reviews a pull request again when the base changed lines beside
  its changes (`same_diff`). In a batch, nothing reads how the members' changes sit together, and the checks alone
  judge it. Path locks keep members' files apart, which makes such clashes rare. See the open questions.
- **One failure holds several pull requests.** A red batch delays every member, and finding the cause costs runs. A
  flaky test now hits several pull requests at once. The rerun comes first, and on December 11 a rerun cost about 15
  minutes.
- **Bursts on the base.** Members merge seconds apart, so the base's push runs start together and compete with the
  next batch's checks for runners. Canceling the in-between runs frees most of those runners.
- **More parts.** A pass, two tables, a workflow wait and new code-host calls. The setting ships off, and today's
  path is the fallback in every case above.

## Out of scope

- Running several tries side by side.
- Batches that span repos.
- Ordering by priority, past putting base fixes first.
- Holding the base for one pull request on a base that requires up-to-date branches.

## Build plan

Each piece is one task with its tests. Pieces 1, 2, 5, 6, 8 and 9 change held paths (`HELD_PATHS`), so each needs an
operator's Merge or a passed security review.

1. **Settings.** `merge_batches` in the task policy, read and checked at startup, with the fallbacks above. A repo's
   registry entry gains `merge_batches` and `cancel_between`. All off by default.
   Paths: `config/task_policy.json`, `src/meta_harness/config`, `src/meta_harness/planner/repos.py`, `tests/config`,
   `tests/planner`
2. **Code-host calls.** New methods on `CodeHost` in `code_hosts/base.py`, beside `merge_pull_request` and
   `bring_base_in`, with the GitHub adapter:
   - `build_batch(repo, branch, base_sha, heads, provenance) -> list[str]`: creates the branch at `base_sha`,
     deleting one left by an earlier try, and merges each head in order. Returns each head's step, or `""` for a
     head that conflicts, which it leaves out.
   - `open_draft(repo, branch, base, title, body) -> int`: opens a draft pull request, or returns the one open for
     the branch. It reuses the lookup `publish` already makes.
   - `tree_of(repo, sha) -> str`: the tree a commit holds.
   - `merge_rules(repo, base) -> MergeRules`: required checks, whether a branch must be up to date, and whether
     merges go through GitHub's merge queue. `required_checks` becomes a reader of it.
   - `cancel_runs(repo, sha, workflows) -> list[int]`: cancels the named workflows' queued and running runs on a
     commit.

   `_bring_base_in`'s call to the merges endpoint becomes a helper that `build_batch` shares. `merge_pull_request`
   takes one more trailer line, for `Merge-Batch:`. A local repo answers none of these: it never batches.
   Paths: `src/meta_harness/code_hosts`, `tests/run_service/test_merge.py`,
   `tests/run_service/test_required_checks.py`, `tests/run_service/test_batch_code_host.py`
3. **Records and rules.** A migration adds `merge_ready` (one row per task waiting, with its head, base, join time,
   batch and leave count) and `merge_batch` (its repo, base, base commit, steps, try, state, draft and deadline).
   `merge_ready` names a task, so it goes in `row_rules.py`. `run_service/merge_batches.py` decides each next step
   from a batch's facts: which rows form the next batch, whose turn it is, what a red try does next, and when a
   deadline has passed. These deciding functions make no code-host or database call, and a thin store sits beside
   them.
   Paths: `src/meta_harness/run_service/merge_batches.py`, `src/meta_harness/run_service/migrations`,
   `src/meta_harness/row_rules.py`, `tests/run_service/test_merge_batches.py`
4. **The pass.** `run_service/batch_pass.py`, started in `worker.py` with `passes.every`. It runs piece 3's
   steps with piece 2's calls: build, open the draft, read the checks, rerun once, the tries, outages, deadlines,
   cancel in-between runs where `cancel_between` is on, and close. It emits `merge_batch` v1.
   Paths: `src/meta_harness/run_service/batch_pass.py`, `src/meta_harness/run_service/worker.py`,
   `src/meta_harness/events`, `tests/events/registered_schemas.json`, `tests/run_service/test_batch_pass.py`
5. **The member's activities.** `run_service/batch_activities.py` holds `join_merge` and `merge_turn`.
   `MergeRequest` gains the batch's facts (`run_service/shared.py`). `merge_pr` gains the batch path: the expected
   base, no base brought in, the `Merge-Batch:` trailer, the parent and tree checks, and the record that passes the
   turn on.
   Paths: `src/meta_harness/run_service/batch_activities.py`, `src/meta_harness/run_service/activities.py`,
   `src/meta_harness/run_service/shared.py`, `src/meta_harness/run_service/worker.py`,
   `tests/run_service/test_merge.py`, `tests/run_service/test_batch_activities.py`
6. **The workflow waits its turn.** `RunTask._merge` joins and waits behind `workflow.patched("merge-batches")`,
   with a recorded history. The status kinds and their sentences go in `said.py`, and the waits in
   `supervisor/rules.py`.
   Paths: `src/meta_harness/run_service/workflows.py`, `src/meta_harness/said.py`,
   `src/meta_harness/supervisor/rules.py`, `tests/run_service/test_replay.py`, `tests/run_service/histories`,
   `tests/said_cases.json`
7. **What people see.** The task's path step and the Repos page's line.
   Paths: `console/src/features/tasks/path.ts`, `console/src/features/repos`,
   `src/meta_harness/planner/repo_health.py`, `tests/planner/test_repo_health.py`
8. **GitHub's merge queue.** `CodeHost.enqueue(repo, number, head_sha)`. On a base whose `merge_rules` name a merge
   queue, `merge_pr` enqueues and the task waits for the merge. Muxxy's batches stand aside on that base.
   Paths: `src/meta_harness/code_hosts`, `src/meta_harness/run_service/activities.py`,
   `src/meta_harness/run_service/batch_activities.py`, `tests/run_service`
9. **This repo's checks and deploy read a batch.** The deploy stops as superseded when its commit's checks were
   canceled and a newer commit on main holds it. `tested_already.py` compares with the batch head that
   `Merge-Batch:` names. A first job in the push workflows may skip the last commit's checks when its tree equals a
   passed batch's head. A person approves the workflow change. This repo only.
   Paths: `.github/workflows/deploy.yml`, `.github/workflows/control-plane.yml`, `.github/workflows/e2e.yml`,
   `deploy/tested_already.py`, `tests/test_deploy.py`
10. **The design.** `docs/technical-design.md`: GitHub's "Merges tied to one commit", Merging, Deploys, and the
    Classes for `run_service` and `code_hosts`.
    Paths: `docs/technical-design.md`

Pieces 1, 2 and 3 share no paths and can run at once. Pieces 4 and 5 need 2 and 3, and share `worker.py`, so they
run one after the other. Piece 6 needs 5, and piece 7 needs 4. Pieces 8 and 9 need 6, and piece 9 merges before
this repo turns `cancel_between` on. Piece 10 comes last. Once pieces 1 to 6 merge, an admin turns
`merge_batches.on` on, on this repo first.

## Checks

- `join_merge` answers `now` for a branch that holds the base when nothing waits and no batch is open. A second task
  that joins in the same seconds waits.
- Two pull requests ready within `gather_seconds` form one batch. A third that arrives while it runs forms the next
  batch once it ends, with no gather wait.
- A batch takes rows in join order, a base fix first, and rows that left a batch before newer ones. A row that left
  `leaves` batches goes alone.
- The build starts the branch at the base's newest commit and merges members in order. A member that conflicts
  leaves, and the rest go on. A build that ran twice opens one draft. The pass deletes a half-built branch and
  builds it again.
- The draft's title, body and closing comments go through `outbound.prepare`, and the fixed-strings test covers
  them.
- A failure the base has too counts as passed. A failed Actions job reruns once. A head with no checks after five
  minutes ends the batch with a setting error. An Actions outage stops the deadline.
- A member whose head moved during a try leaves, and the pass rebuilds the batch without it.
- Each member merges at its reviewed head with no base brought in. Its commit has its own `Version:` line,
  provenance trailers and `Merge-Batch:`.
- A base that moved before a member's turn stops the merging, and the members after it go back ahead of newer rows
  with their leave counts unchanged. A goal that turned `auto_merge` off ends its member `ready`, with the same
  effect on the rest.
- A tree that differs from its step logs an error marked `defect` and stops the batch.
- A red batch of one names its member. A red batch of five tests its first three next. A half that passes merges,
  and the rest go back. `tries` and `leaves` cap the search.
- A member sent back brings the base in and runs its own checks. Its review stands when its diff did not move.
- The last merge closes the draft and deletes its branch.
- With `cancel_between` on, once member k+1 merges, the pass cancels the runs on commit k of workflows that passed on
  the batch. It never cancels a run on the base's newest commit or a deploy's run. With it off, it cancels nothing.
- A change to a workflow file, a local repo and a base that requires up-to-date branches never batch. A base with a
  merge queue enqueues (piece 8).
- No batch module imports the model client.
- The histories from before the patch replay, and so does the new path's.
- `merge_batch` v1 is in `tests/events/registered_schemas.json`, each new kind has its sentences, and
  `tests/test_principles.py` passes with the new waits.
- Repo health serves the open batch, and the task's path shows its step.

## Open questions

1. Should a member whose changes sit beside lines that the base or an earlier member changed get a review again, as
   `same_diff` gives a single pull request today? That review costs a model call, which batches otherwise avoid.
2. Can a merge through GitHub's merge queue carry the `Version:` line and provenance trailers? We have not found a
   commit message field on the enqueue call. If it has none, should Muxxy write them into the pull request's
   description, or leave the queue to repos that do not work out versions from their history?
3. For a repo whose checks skip draft pull requests, should the batch open as ready for review instead, with its
   body asking people not to merge it?
4. Should an operator's Merge skip the ready list and merge alone at once?
5. Should `gather_seconds` and `max_members` follow each repo's check time? A repo whose checks take two minutes
   gains less from a minute's gathering.
6. Should `cancel_between` turn on with batches for every repo whose deploy handles a superseded commit?
7. Should tries run side by side, as several drafts at once, to find a failing member sooner for more runner time?
