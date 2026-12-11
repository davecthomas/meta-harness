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
2. On green, the batch lands on the base in one push of the commit its checks passed. Each pull request lands as
   its own commit, with its task's `Version:` line and provenance trailers, and shows as merged.
3. The base moves once, from the commit Muxxy built the batch on to the commit its checks passed. It never holds
   part of a batch, so no part of one runs main's checks or deploys alone.
4. A pull request that conflicts with the others, or breaks the combination, leaves the batch and goes back to its
   task. The others still merge.
5. A batch calls no model: no new review and no spend.
6. Each task learns that its pull request merged the way it does now. A merge a person asked for lands whatever
   the goal's `auto_merge` says, as today.
7. A base whose rules refuse a direct push, or that uses GitHub's merge queue, still merges correctly.
8. Batches ship off. An admin turns them on for the deployment, and can turn them off for one repo.

## Where things are

- **The merge step.** `RunTask._merge` (`run_service/workflows.py`) reads the goal's `auto_merge`
  (`goal_auto_merge`), unless an operator or the Task Manager asked for the merge (`asked_for`). It waits while the
  base fails its checks (`_wait_for_base`), and runs the security review a held path needs. Then it calls the
  `merge_pr` activity.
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
  push workflows run each main commit's checks to the end (`control-plane.yml`, `e2e.yml`).
- **This repo's deploy** (`.github/workflows/deploy.yml`). Each push to main starts one, and one runs at a time. A
  newer push replaces a deploy still waiting. A running deploy is never canceled, and it ships its own commit. It
  waits for that commit's checks, unless the commit's tree equals its merged pull request's head tree and that head
  passed (`deploy/tested_already.py`). A check that fails there stops the deploy, which opens an issue. A push that
  changes only documentation deploys nothing (`deploy/production_needs.py`).

## The design

### One batch at a time per repo and base

Muxxy keeps a ready list: the pull requests ready to merge into each repo's base. One **batch** at a time holds the
base. While a batch is open, no other Muxxy merge lands on that base. A batch has one to `max_members` pull requests.
The batch holds the base from the moment it forms until its one push lands it. The repo's merge lock covers that
push.

### Joining

By the time `_merge` reaches `merge_pr`, it has decided Muxxy may merge. A merge an operator or the Task Manager
asked for (`asked_for`) decides yes whatever the goal's `auto_merge` says. Otherwise `_merge` reads the goal's
`auto_merge`. The base was not failing its checks, and any security review passed. At that point the workflow calls
a new activity, `join_merge`, before `merge_pr`:

- When the branch holds the base's newest commit, nothing waits and no batch is open, the answer is `now`. The task
  calls `merge_pr` as today, which merges at once. Its row keeps a second task from taking `now` in the same seconds.
- Otherwise the task's row goes on the ready list with its head commit, and the task waits its turn.

The member keeps that one decision for the life of the batch. Nothing reads `auto_merge` again while it waits, as
nothing reads it between `_merge`'s decision and its merge today. A person who wants to stop a waiting member
cancels its task, which takes it out of the batch.

Every task pull request Muxxy would merge now may join, from any goal. These merge alone, as today:

- A change to a workflow file, or to a file a changed workflow runs: the change `code_hosts.workflow_change` reads
  is not empty. See [Edge cases](#edge-cases).
- A local repo (`code_hosts.is_local`). It runs no checks to share.
- A base whose rules refuse a direct push from Muxxy. See [Edge cases](#edge-cases).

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
   Each merge commit gets the message `merge_pull_request` writes for that member today: its title, its task's
   `Version:` line and its provenance trailers. That commit becomes the member's own commit on the base.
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

### Landing the batch

On green, the pass lands the whole batch with one push:

1. It runs each member through the gate `merge_pr` runs today: a change to `HELD_PATHS` needs an operator's Merge or
   a passed security review at that head (`operator_merge_paths`, `_pull_passed`). The gate becomes one function
   that both call. A member it holds leaves, and the pass rebuilds the batch without it.
2. It reads each member's head once more. A member whose head moved leaves the same way.
3. Under `merge_lock`, it moves the base to the draft's head in one fast-forward (`advance_base`). GitHub refuses a
   ref update that is not a fast-forward. So the push lands only while the base is still at the batch's base commit,
   and nothing can land in between.
4. GitHub marks each member's pull request merged, since its head commit is now on the base. The pass records each
   member as landed, with its own merge commit.
5. It closes the draft if GitHub left it open, and deletes the batch branch.

Each member lands as a merge commit on main's first-parent line, where a single pull request today lands as a
squash commit. `versioning.py` counts first-parent commits, so each member still bumps the version once, by its own
`Version:` line. The member branch's own commits come into main's history as second parents. A revert of one
member is `git revert -m 1` of its merge commit.

A member's head never changes in a batch. So the base receives exactly the commit each review read, and a security
review's digest still matches it.

GitHub refuses the fast-forward when the base moved: a person merged, or a workflow from before the patch did. The
pass then rebuilds the batch on the new base. That costs one more run of the checks and does not count as a try. A
push the base's rules refuse ends the batch with a setting error (see [Edge cases](#edge-cases)).

### When the checks fail

After the rerun, a red batch finds the member that broke it by testing halves:

- In a batch of one, that member broke it.
- Otherwise the next try tests the first half, rounded up, on the same base commit, as a new branch and draft. The
  draft before it closes with a comment that names the next.
  - If that half passes, it lands. The rest go back to the ready list ahead of newer rows, and form the next batch
    on the new base.
  - If it fails, the search goes on inside that half, and the rest go back to the ready list.
- A batch takes at most `tries` (4) tries after its first. Past them, the members still in it go back to the ready
  list, and each leave counts.

The member found leaves with the names of the failed checks. Its loop brings the base in (`bring_base`), which now
holds the members that landed. Its own checks then fail on its own pull request, and a fix run gets the job's log,
as today. If its own checks pass after all, its review stands when its diff did not move (`same_diff`), and it joins
again. A member that has left `leaves` (2) batches goes in a batch of one from then on. That caps how often one pull
request can hold the others up.

### How each task learns its pull request merged

A landed member's `merge_turn` answers `landed`, and its workflow calls `merge_pr` as it would have. `merge_pr`
reads the pull request and finds it merged (`_merged`, the check that already handles a merge whose answer was
lost). It emits `pull_request_merged` with the member's own merge commit, from the batch's record. Tracker
progress, the shipped version and the task's close read the same records as before.

Unlike a single merge, main's push checks and its deploy run only on the commit the push landed: the batch's head.
So `merge_pr` hands `_after_merge` that commit to watch, and each member reads Live once it deploys. The batch's
head holds each member's own merge commit, which the member's event names.

### Checks on the base between members

A finding from PR #1416: when its five members merged, each merge commit on main started its own full set of runs.
The commits between the first and the last held the runners, and the last commit's checks waited behind them.
Dependabot pull requests that opened at the same time made the wait longer.

Merged one at a time, those in-between commits can also go live alone. This repo starts a deploy for each push to
main at once, and a running deploy is never canceled and ships its own commit. So the first member's commit can
deploy while the later members are already on main, though the batch passed only on the full set. That commit's
checks can fail and open a deploy issue. If merging stops partway, the partial set stays main's newest commit,
untested as a whole.

The rule: **a batch reaches the base in one push, at the commit its checks passed.** The base never holds part of a
batch as its newest commit. GitHub runs push workflows once for a push, on its head. So main's checks run once, on
the tested commit, and one deploy runs, for that commit. Nothing checks or deploys an in-between commit on its own,
so none can open a deploy issue. A batch that stops before its push leaves the base where it was. The draft's own
checks ran on that same commit, so this repo's deploy finds them passed there.

The options weighed:

- **The deploy waits for the batch's last commit.** Members merge one at a time, each with a trailer that names
  the batch, and the deploy skips a commit the trailer marks as in-between. Every repo's deploy needs that change,
  and Muxxy cannot make it for them. Each in-between commit still starts main's checks, which Muxxy would have to
  cancel, with the App's Actions: write grant. A stop partway still leaves an untested partial set as main's newest
  commit, one the trailer has already marked as in-between.
- **The deploy ships only a tree a passed check covered,** with `tested_already.py` taught to accept a passed
  batch's head. Main's own checks on an in-between commit still pass or fail by themselves. So the first member's
  commit can still deploy alone or open an issue, unless the deploy also reads the trailer. It needs the same change
  in every repo.
- **One fast-forward of the tested branch.** Chosen. It changes no repo's checks or deploy, cancels nothing and
  leaves no partial state. GitHub refuses a ref update that is not a fast-forward, so a person's merge in the
  meantime cannot slip in.

What the choice changes:

- Members land as merge commits on main's first-parent line in place of squash commits
  ([Landing the batch](#landing-the-batch)).
- Muxxy moves the base's ref itself. That needs the GitHub App's Contents: write grant, which it already holds to
  write task branches (`WRITE_CODE`). The base's rules must allow the push: no rule that requires a pull request or
  linear history, and no push restriction that leaves the App out. `merge_rules` reads them, and a base that
  refuses gets no batches ([Edge cases](#edge-cases)).
- A batch needs no Actions grant, and Muxxy cancels no runs.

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
repo. A bad value falls back to its default through `fallback.py`, and the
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

**A base that refuses a direct push.** Muxxy reads the base's rules with a new `merge_rules`: branch protection
and rulesets, for a rule that requires a pull request or linear history, a push restriction, and a `merge_queue`
rule. Muxxy forms batches only on a base that lets the App push to it. A push those rules refuse anyway ends the
batch, and its members go back to the ready list. Muxxy logs a setting error (`CodeHostSettingError`), which System
health shows with the fix, and forms no batch there until an admin changes the repo's entry.

- With GitHub's merge queue on for the base, Muxxy adds the pull request to the queue at its reviewed head where it
  would merge (`enqueue`, through the `enqueuePullRequest` mutation). Then it waits for GitHub to merge it. GitHub's
  queue does the batching, with the repo's `merge_group` checks. Muxxy's own batches stand aside on that base. Today
  Muxxy merges directly and never uses the queue.
- Otherwise Muxxy takes today's path on that base: it brings the base in and checks again, one pull request at a
  time.

**A member's head changes while its batch runs.** A person pushed to its branch, for example. The pass sees the new
head, the member leaves, and the pass rebuilds the batch without it. A push in the seconds between the last read
and the fast-forward lands the old head. GitHub then leaves that pull request open, since its newest commit is not
on the base, and its diff shows only the new commits. `merge_pr` finds it open at a new head (`head_changed`), and
the member's loop takes the new commits through checks and review, as now.

**A member that changes a workflow file.** It never joins a batch. Building the batch would push its workflow change
to a new branch outside `GitHub.publish`, which pushes only the exact change a person or a security review approved.
GitHub would also run the changed workflow there, with the repo's secrets. The App would need Workflows: write for
that push and for the base's. So it merges alone on today's path. The same holds for a change to a file a changed
workflow runs.

**Held paths.** A member that changes a held path joins only after an operator's Merge or a passed security review,
as today. The pass runs the same gate again before the push.

**A person merges into the base mid-batch.** While a try runs, the pass sees the base move and rebuilds on the new
base. That costs one more run of the checks and does not count as a try. If the base moves after the pass's last
read, GitHub refuses the fast-forward, and the pass rebuilds the same way. Nothing lands on a base the batch's checks
did not cover.

**A person closes the draft.** Muxxy takes that to mean the person wants these merged one at a time. The batch ends,
and its members merge alone. A person who marks the draft ready and merges it puts every member's work on the base in
one commit with no `Version:` line. Muxxy then closes each member's pull request with a comment that names the
draft, and each task closes with that reason. The draft's body asks people not to merge it.

**Deploys.** A batch lands in one push, so the base's push workflows start once, deploys included, for the commit
the batch passed. No member's commit deploys alone, and none opens a deploy issue of its own
([Checks on the base between members](#checks-on-the-base-between-members)). This repo's deploy and its checks need
no change.

**Text on GitHub.** The draft's title and body, and each closing comment, go through `outbound.prepare` with a
GitHub `Context`, as fixed text from this code, for engineers. The strings pass speak-simply and no-ai-slop2 before
they merge (`tests/outbound/test_fixed_strings.py`). The body lists each member's pull request. It says the checks
run there once for all of them, and that Muxxy then lands this exact commit on the base. It asks
people not to merge it. It names no task or goal, since one batch can hold several owners' work.

**Spend.** Nothing in a batch calls a model. A batch makes no `ai.ask` call, holds no spend limit and needs no
payer. Its work is `Work.for_deployment("merge batch")`. A test fails a batch module that imports the model client.
The checks run on the repo owner's GitHub Actions minutes, as every task pull request's checks do. A batch of N that
passes runs them once, where today's loop runs them up to N(N+1)/2 times. Each extra try of a red batch costs one
more run.

**Temporal.** The workflow's new steps go behind `workflow.patched("merge-batches")`: `join_merge` and the wait for
`merge_turn`. A workflow from before the patch merges as now. If it merges into
a base a batch holds, the batch sees the base move and rebuilds. Record a history of the new path and keep the old
ones (`tests/run_service/test_replay.py`). The batch itself is no workflow. Its state is in Postgres, and the pass
moves it on.

A waiting member asks `merge_turn` every 30 seconds, and every 10 once its batch has passed. The answer says when to
ask next, so a replay reads that from the history. The deadlines bound the wait, so a member's history stays far
below Temporal's event limit.

**Restarts and deploys of Muxxy.** A batch's state is in two tables, and each step can run twice without harm. A
build starts over on a fresh branch. `open_draft` returns the draft already open for its branch. A push asked again
finds the base already at the batch's head. When a deploy restarts the worker mid-step, the next pass goes on from
the row.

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
rebuilds the batch without it. `drain` changes nothing: running tasks still merge through batches.

## What people see

- **The task's status.** New kinds in `said.py` `KINDS`, so the card, `TaskList`, the tracker post and the status
  event all say the same words. The facts hold the draft's number, how many others are in the batch, and the try.
  The status names the others by pull request number only, since the reader may not see their tasks. For example:
  - `merge_waiting`: `The review of {pr} passed.` and `It waits its turn to merge into {base}.`
  - `merge_batch_testing`: `{Pr} is tested with {others} other pull requests in {batch}.` and
    `They land together once the checks pass, each as its own commit.`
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
- **System health.** A base whose rules refused the push (a setting), a repo whose batches get no checks (a
  setting), and a grant the App lacks to create the branch (`GrantMissing`, as today). An Actions outage shows as
  it does now. Warning and error messages keep their words once merged (`problems.signature`).
- **Events.** One new type, `merge_batch` v1, emitted for each member at each step. It holds the batch, the repo
  and base, the draft's number, the step, the try, the members' pull requests, and why a member left or the batch
  ended. Each event names the member's task, so the row rules show each owner their own.

## Principles it serves

- **Principle 1, merged work:** more merges an hour from the same checks.
- **Principle 2, a pull request merges when main is better with it:** each member passed its own review and checks,
  and the batch checks the combination before any member lands.
- **Principle 3, progress is kept:** a member's head never changes, so the base receives the commit its review read.
  No merge sends another pull request around the loop.
- **Principle 4, the obvious next step:** forming a batch, rerunning a flaky job and finding the member that broke
  it ask nobody.
- **Principle 5, no step repeats without limit:** `tries` caps a batch, and `leaves` caps a pull request.
- **Principle 7, every decision shown:** the status kinds and `merge_batch` events.
- **Principle 9, spend:** a batch spends nothing.
- **Principle 11, the repo's own checks and deploy:** they judge the batch, and Muxxy runs them once for many pull
  requests. Main's checks and the deploy then run once, on the commit the batch passed, with no change to either.
  Muxxy batches only where the base's rules let it push, and uses GitHub's merge queue where the repo has one.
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
- **Merge commits on main.** Members land as merge commits, and their branches' own commits come into main's
  history. `git log --first-parent` reads one commit per pull request, as today. A plain `git log` also shows each
  run's commits.
- **Fewer bases qualify.** A base that requires pull requests or linear history gets no Muxxy batches. GitHub's
  merge queue covers those where the repo has one.
- **GitHub's word that a member merged.** The design relies on GitHub marking a pull request merged once a push
  puts its head on the base. Piece 4 confirms that before it merges.
- **More parts.** A pass, two tables, a workflow wait and new code-host calls. The setting ships off, and today's
  path is the fallback in every case above.

## Out of scope

- Running several tries side by side.
- Batches that span repos.
- Ordering by priority, past putting base fixes first.
- Holding the base for one pull request on a base that refuses Muxxy's push.

## Build plan

Each piece is one task with its tests. Pieces 1, 2, 5, 6 and 8 change held paths (`HELD_PATHS`), so each needs an
operator's Merge or a passed security review.

1. **Settings.** `merge_batches` in the task policy, read and checked at startup, with the fallbacks above. A repo's
   registry entry gains `merge_batches`. All off by default.
   Paths: `config/task_policy.json`, `src/meta_harness/config`, `src/meta_harness/planner/repos.py`, `tests/config`,
   `tests/planner`
2. **Code-host calls.** New methods on `CodeHost` in `code_hosts/base.py`, beside `merge_pull_request` and
   `bring_base_in`, with the GitHub adapter:
   - `build_batch(repo, branch, base_sha, members) -> list[str]`: creates the branch at `base_sha`, deleting one
     left by an earlier try. Then it merges each member's head in order, with that member's merge message. Returns
     each member's merge commit, or `""` for one that conflicts, which it leaves out.
   - `open_draft(repo, branch, base, title, body) -> int`: opens a draft pull request, or returns the one open for
     the branch. It reuses the lookup `publish` already makes.
   - `merge_rules(repo, base) -> MergeRules`: required checks, whether the App may push to the base directly, and
     whether merges go through GitHub's merge queue. `required_checks` becomes a reader of it.
   - `advance_base(repo, base, to_sha) -> bool`: moves the base to `to_sha` only as a fast-forward. False when
     GitHub refuses because the base moved.

   `_bring_base_in`'s call to the merges endpoint becomes a helper that `build_batch` shares. The message
   `merge_pull_request` writes becomes a function that `build_batch` calls for each member. A local repo answers none
   of these: it never batches.
   Paths: `src/meta_harness/code_hosts`, `tests/run_service/test_merge.py`,
   `tests/run_service/test_required_checks.py`, `tests/run_service/test_batch_code_host.py`
3. **Records and rules.** A migration adds `merge_ready` (one row per task waiting, with its head, base, join time,
   its decision to merge, batch and leave count) and `merge_batch` (its repo, base, base commit, members' merge
   commits, try, state, draft and deadline). `merge_ready` names a task, so it goes in `row_rules.py`.
   `run_service/merge_batches.py` decides each next step from a batch's facts: which rows form the next batch, when
   it lands, what a red try does next, and when a deadline has passed. These deciding functions make no code-host or
   database call, and a thin store sits beside them.
   Paths: `src/meta_harness/run_service/merge_batches.py`, `src/meta_harness/run_service/migrations`,
   `src/meta_harness/row_rules.py`, `tests/run_service/test_merge_batches.py`
4. **The pass.** `run_service/batch_pass.py`, started in `worker.py` with `passes.every`. It runs piece 3's steps
   with piece 2's calls: build, open the draft, read the checks, rerun once, the tries, outages, deadlines, the gate,
   the push, the record and the close. It emits `merge_batch` v1. Before it merges, confirm on a scratch repo that
   GitHub marks a pull request merged once a push puts its head on the base.
   Paths: `src/meta_harness/run_service/batch_pass.py`, `src/meta_harness/run_service/worker.py`,
   `src/meta_harness/events`, `tests/events/registered_schemas.json`, `tests/run_service/test_batch_pass.py`
5. **The member's activities.** `run_service/batch_activities.py` holds `join_merge` and `merge_turn`.
   `MergeRequest` gains the batch's facts (`run_service/shared.py`). `merge_pr` gains the batch path: it reads a
   landed member's pull request, finds it merged, and emits `pull_request_merged` with the member's own merge
   commit. It hands `_after_merge` the batch's head to watch. The held-path gate becomes one function that `merge_pr`
   and the pass both call. The piece adds `merge_batches.py`, `batch_pass.py` and `batch_activities.py` to
   `HELD_PATHS`, since they decide what lands on the base.
   Paths: `src/meta_harness/run_service/batch_activities.py`, `src/meta_harness/run_service/activities.py`,
   `src/meta_harness/run_service/shared.py`, `src/meta_harness/run_service/worker.py`,
   `tests/run_service/test_merge.py`, `tests/run_service/test_batch_activities.py`
6. **The workflow waits its turn.** `RunTask._merge` joins and waits behind `workflow.patched("merge-batches")`,
   with a recorded history. It passes its one decision to merge into `join_merge` and reads no flag again. The
   status kinds and their sentences go in `said.py`, and the waits in `supervisor/rules.py`.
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
9. **The design.** `docs/technical-design.md`: GitHub's "Merges tied to one commit", Merging, Deploys, and the
   Classes for `run_service` and `code_hosts`.
   Paths: `docs/technical-design.md`

Pieces 1, 2 and 3 share no paths and can run at once. Pieces 4 and 5 need 2 and 3, and share `worker.py`, so they
run one after the other. Piece 6 needs 5, and piece 7 needs 4. Piece 8 needs 6. Piece 9 comes last. Once pieces 1
to 6 merge, an admin turns `merge_batches.on` on, on this repo first. This repo's checks and deploy need no change.

## Checks

- `join_merge` answers `now` for a branch that holds the base when nothing waits and no batch is open. A second task
  that joins in the same seconds waits.
- Two pull requests ready within `gather_seconds` form one batch. A third that arrives while it runs forms the next
  batch once it ends, with no gather wait.
- A batch takes rows in join order, a base fix first, and rows that left a batch before newer ones. A row that left
  `leaves` batches goes alone.
- The build starts the branch at the base's newest commit and merges members in order, each with its own merge
  message. A member that conflicts leaves, and the rest go on. A build that ran twice opens one draft. The pass
  deletes a half-built branch and builds it again.
- The draft's title, body and closing comments go through `outbound.prepare`, and the fixed-strings test covers
  them.
- A failure the base has too counts as passed. A failed Actions job reruns once. A head with no checks after five
  minutes ends the batch with a setting error. An Actions outage stops the deadline.
- A member whose head moved during a try leaves, and the pass rebuilds the batch without it.
- On green, one fast-forward moves the base from the batch's base commit to the draft's head, and the base's ref
  moves once per batch. Each member's commit on the base has its own `Version:` line and provenance trailers, and
  `versioning.py` bumps the version once for each member.
- A base that moved before the push makes GitHub refuse it. The pass then rebuilds on the new base without counting
  a try. A base whose rules refuse the push ends the batch with a setting error.
- The pass runs the held-path gate before the push, and a member it holds leaves.
- A member whose merge a person asked for lands whatever its goal's `auto_merge` says. A goal that turns
  `auto_merge` off while its member waits leaves the member in the batch. Canceling the task takes it out.
- A landed member's task emits `pull_request_merged` with its own merge commit, and its after-merge watch reads the
  batch's head.
- A red batch of one names its member. A red batch of five tests its first three next. A half that passes lands,
  and the rest go back. `tries` and `leaves` cap the search.
- A member sent back brings the base in and runs its own checks. Its review stands when its diff did not move.
- After the push, the pass closes the draft if it is open and deletes its branch.
- A change to a workflow file, a local repo and a base whose rules refuse the push never batch. A base with a merge
  queue enqueues (piece 8).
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
6. On a base that requires pull requests, should an admin add the App to the rule's bypass list so the base gets
   batches, or should that base rely on GitHub's merge queue?
7. Should tries run side by side, as several drafts at once, to find a failing member sooner for more runner time?
