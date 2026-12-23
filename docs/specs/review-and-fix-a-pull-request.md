# Review and fix a pull request

## Why

A person can ask Muxxy to build from issues, a document or a description, but not to finish a pull request that
already exists. Muxxy has the loop that finishes one: it brings the base in, waits for the checks, has another
model review the change, and runs a fix for each failed check, conflict and blocking finding until the review is
clean. That loop ran only on pull requests Muxxy opened. A description goal that says "review PR #12 and fix it" is
planned into tasks that start from the default branch and open new pull requests, so nobody works on PR #12.

This adds a goal type that hands an existing pull request to that loop. A goal of this type may also stop after one
review: Muxxy posts the review on the pull request and pushes nothing to it.

## What a person does

1. **New goal, step 1:** the card "A pull request" (`said.GOAL_TYPE_CARDS`, type `pull_request`).
2. **Step 2, "Which repository?":** one repo, picked from the person's repos. No tracker: the goal files no issue.
3. **Step 3, "Which pull request?":**
   - A picker of the repo's open pull requests (`GET /v1/repos/{owner}/{name}/pulls`), offered as the person types.
     One Muxxy cannot push its fixes to alone shows with its reason and cannot be picked: from a fork, opened by
     Muxxy (its label, or an `mh/` branch), merging into another branch than the default, with the default branch
     as its own branch, or with another open pull request merging into its branch. While the list cannot be read,
     the field takes a pasted address.
   - "What to check or fix", optional. Left empty, the goal's statement is "Review and fix pull request #N.", or
     "Review pull request #N." for a goal that stops after Review and comment. The pull request's own description
     says what it is for.
   - **Stop after**, left to right: "Review and comment", "Review, comment, and fix" or "Merge". It starts on Review,
     comment, and fix (`GoalType.default_stop`), so a person merges a pull request someone else wrote unless the
     goal's owner picks Merge.
4. **Step 4:** autonomy, budget and Start after. A note says Stop after decides the merge, whatever the level. The main
   button is "Save and review", "Save, review, and fix" or "Save, review, fix, and merge", as Stop after says, and the
   note under it says what that stop does.

The goal's title is "Review #N: <the pull request's title>", cut to 80 characters, so no model call writes one.

## Merge is a stop

The pull request type has three stages: `comment` (named "Review and comment" on its pages), `build` ("Review,
comment, and fix") and `merge`. The stage `comment` sits between `plan` and `build` in `goal_types.STAGE_ORDER`, and
only this type has it. A goal that stops after it is in it (`goal_types.stage_from`); any other pull request goal is in
`build`. Its stop decides whether Muxxy merges, whatever its autonomy:

- `goal_types.merges_by_stop(kind)`: the type has a `merge` stage. Only this type has one today.
- The goal's `auto_merge` holds the answer, so every reader (the run service's merge, the Task Manager, needs)
  follows the stop. `store.update` sets it from a new stop and leaves it alone when the autonomy changes. Only Merge
  merges (`goal_types.merging`). An older caller's `auto_merge` never moves a goal off Review and comment.
- Each type serves its stages' names (`labels` on `GET /v1/goals/types`, `stage_labels` on a goal row), from
  `said.STAGE_LABELS` and `said.TYPE_STAGE_LABELS`. Stop after and the stage line read them.
- On Muxxy's own repo the goal may not stop after Merge: a change there waits for the people who may approve it
  (`change_gate.py`), and a pull request Muxxy did not open names none of them. It may stop after Review and comment,
  or Review, comment, and fix. A new goal and an edit of one (`store.update`) are both held to this.

## What the planner does

- **The type.** `goal_types.PULL_REQUEST`, before the Self-healing system in `TYPES`. `worked_out` reads it from the
  goal's new `pull_request` column before any other field. `goal_types.adopts(goal)` asks it.
- **The column.** Planner migration 0132 adds `planner.goal.pull_request` (GitHub's own spelling of the URL) and a
  unique partial index on it for goals not met or canceled.
- **Create (`make_goal`, `pull_request_goal.py`).** A request with `pull_request`:
  - takes no label, refs, spec or watch, and names only the pull request's repo, checked by `goal_repos`;
  - reads the pull request as the person: it must be among the repo's open pull requests, pass the picker's
    rules, and its branch must not be protected;
  - stores no tracker or tracker settings, and skips the "needs issues" check and the pick-up status;
  - refuses one an open goal holds, naming that goal (`owners.named_goal`);
  - starts the goal at once, with an empty plan its creator approved (`goals.start_approved`, which the watching
    goal now shares, with the plan source `pull_request`), and sweeps it at once. No planning run starts.
- **Never planned.** `goal_moves.replannable` is false for this type, so no Plan again, replan or Change goal save
  starts a planning run. The planner refuses Add issues for it.
- **The task (`sweep.py`).** The sweep of such a goal skips every step that reads issues and labels. It makes the
  goal's one task through `sweep.new_task` when the goal has none in any status, so a canceled task is never run
  again by a sweep. Its kind is `pull_request_review` for a goal that stops after Review and comment, else
  `pull_request` (`pull_request_goal.task_kind`). Type `feature`, no acceptance checks or paths, external ref
  `pull-request:<goal id>`, title "Review #N: <title>" or "Review and fix #N: <title>", its text the goal's
  statement, and `pr_url` set from the start (`TaskIn.pr_url`, allowed only for these two kinds and required by
  them, `kinds.ADOPTED`). The sweep sets the task's kind once, and Change goal locks Stop after.
- **Met.** Once its task closed, or once a pull request that canceled its task reads as merged (a person reopened
  and merged it). The `goal_met` reason is "its pull request merged", or "Muxxy posted its review" for a task that
  only reviewed. One still closed waits for its owner.

## What the task does

Its workflow never makes a coding run. Every start (the first, a Retry, a Merge) goes to the review loop through the
path a sent-back task takes (`RunTask._resume`), behind `workflow.patched("adopted-pull-request")`, asked only for
this kind, with a recorded history.

- **The fixer.** The task's pin, else the router's first candidate at the task's floor, routed on each start and
  recorded. It is the loop's writer, so it never reviews. A route with no candidate fails the task.
- **Fixes go to the author's branch.** A fix round's `PublishRequest` names the pull request's branch, so the push
  goes there, with `--force-with-lease`: a push the author made meanwhile is never overwritten.
- **The merge.** As the goal's stop says. The merge commit names no `Version:` kind (`version_kind`), so the pull
  request's own title decides it.
- **An ended pull request.** Merged: the task closes. Closed without merging: the task ends canceled with the kind
  `pull_closed_before` ("Reopen the pull request, then retry the task."), and no run starts.

## A task that only reviews

A task of kind `pull_request_review` runs the same loop behind a second patch, `workflow.patched("adopted-review-only")`,
asked only for that kind, with its own recorded history (`patched-adopted-review-only`). A task of kind
`pull_request` never asks it, so its recorded history replays as it ran.

- It waits for the pull request's checks, runs one review round and posts it on the pull request, as a review round
  always does. Then it ends with the outcome `reviewed`: the task closes with the kind `pull_reviewed` ("Muxxy
  reviewed PR #N and posted its review. It changed nothing on the pull request.").
- It pushes nothing: it never brings the base into the branch, runs no fix (for failed or stopped checks, a conflict
  or a finding) and never merges. Failed or stopped checks go on to the review, and the task's page says they failed.
- A Merge asked of it reviews instead, and the Task API refuses Merge for it, from a person and from the Task Manager.
  No clean review from before stands in for a new one.

## Never closing a person's pull request

- One rule, `pulls.closes(task)`: Muxxy closes a pull request and deletes its branch only when it opened it. A former
  Muxxy dev's goal (`former_devs.py`) and a repo taken off a goal (`goal_save.py`) read it, and cancel the task only.
- The Task API refuses Start over for such a task, from a person (`requeue`) and from the Task Manager (`drive`), and
  refuses `reopen`. Retry always resumes at its review.
- The Task Manager never picks Start over for one (`_start_over_left`), and its page never offers it (`_served`).
- The workflow reads a `restart` resume of such a task as a review.

## The console

The card, the steps above, the create body, and the goal page's "Pull request" row in place of "Issues from". Change
goal locks the pull request, the repo, the text and Stop after. The task page shows no "Issue" row for a task of
either kind. Help and Stop after's tip name the three stops. A goal with
no task yet says "Muxxy is making the task that reviews the pull request." Help names the card.

## Not in this change

- Pull requests from a fork, into another branch than the default, on a protected or default branch, stacked, on a
  local repo, or older than the repo's 100 most recently changed open ones.
- More than one pull request in a goal, or changing a goal's pull request.
- Hiding the goal page's Plan tab, which shows the empty approved plan.
- Known side effects on the author's pull request: base merges before any review, fix-round sections in its
  description (a read and a write, so an edit made in between can be lost), pushes that may dismiss approvals,
  a squash merge whose message is Muxxy's, and a restart of its checks that closes and reopens it when the default
  branch changed a workflow file.
- A Merge stop for the other goal types, Stop after as a slider, and Help on how merging works: filed as their own
  issues.
- A locked pull request review skill, on a review core shared with the document and plan reviews: its own pull
  request next.
- The design doc: its notes go in this pull request's description, for the next docs pull request.
