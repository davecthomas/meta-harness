# Brief: every page tells a stopped check from a failed one

First read `docs/specs/whose-failure-handoff/build-rules.md` and follow it. Then:

    git fetch origin && git checkout -b VL-16183-pages-say-stopped origin/main

Commit subject: `fix/pages-say-stopped: the Checks tab, the board and the settings say a check stopped, where they said it failed`

## The problem

The spec: "Every page says what happened, in the same words."

The code host says how a check ended: passed, failed or stopped, with why it stopped, GitHub's reason and its time limit (`CheckRun.ended`, `stop`, `reason`, `limit_seconds`; `check_details` serves the same fields on each check). The task's path says it since the pull request before this one. These places still read a stop as a failure, or read GitHub's own conclusion word (check each in the code as it is now):

- `console/src/features/tasks/Checks.tsx` decides a check's badge and label from `conclusion`: a check stopped at its time limit reads "Failed (timed_out)", a canceled one "Failed (cancelled)". `PullCheck` in `console/src/features/tasks/api.ts` declares none of `ended`, `stop`, `reason`, `limit_seconds`, `skipped`, `neutral`.
- `GET /v1/pulls/{task_id}/checks` (`planner/service.py`) counts every check that did not pass in `failed`, so its `state` and the tab's label say "Checks (failed)" for a stop.
- `planner/service.py` `last_deploy` (near the checks route) shows a deploy check that stopped as "failed". Found by the build of `fix/stopped-not-failed` on 2026-12-14: read it and give it the same answer the checks route gets.
- `planner/progress.py` `pull_request_view` passes the newest checks event's state through, and the console's `IssueProgress.checks.state` type knows only passed, failed, pending and none. `GoalBoard.tsx` draws a badge from it, and decides whether to show the server's line by matching the words "Checks failed" with a regular expression. `planner/board.py` says "Checks failed. Muxxy is ..." only for the state `failed`.
- `console/src/features/config/remedies.ts` describes the `rerun_checks` setting as "Off: a fix run starts as soon as a check fails". The setting now also turns off the one start a stopped check gets.
- `planner/lessons.py` and `tasks/performance.py` read the checks events' states.

## What `fix/stopped-not-failed` added (merged before you; read its code first)

- `failures.unpassed(runs)` is the one read of which completed checks on a commit did not pass and count, and `failures.replaced_without_newer(runs)` the one rule for a replaced check whose newer run is not on the commit. `base_repair.unpassed` is gone. No reader filters "completed and not passed" itself, except the two that judge a merge commit by a newer commit, which the docstring names.
- `code_hosts.checks_state` answers one of `code_hosts.CHECKS_STATES` (stopped among them), with `stopped` (names) and `unpassed` (runs) beside `failed`. `base_failures.state_of` is the one answer for "how a head's checks stand once the base's failures are taken out".
- `pulls.MERGEABLE` has `checks_stopped`, and `rules.MERGEABLE` is that list. `rules._stopped_check` sends a ready task with a stopped check back through its review loop. Kinds: `merge_check_stopped`, `merge_check_stopped_tries_used`, `ready_check_stopped`, `merge_refused_check_stopped` (a cause in `failures.CAUSES`).
- A ready task may be retried (`tasks/store.py` `RETRYABLE`): it goes back through its review loop.
- `said.stopped_facts` builds the data a sentence about stopped checks names. `checks_again.of_run` has no `stop` parameter, and `code_hosts.merge_check_as_judged` no `held`.

## What `fix/restart-on-workflow-change` added (merged before you; read its code first)

- `checks_again.restart(...)` closes and reopens a pull request and writes its ledger row, for the wait and the Restart checks button alike. `checks_again.restarted_at(row, head)` is the one rule for "the checks were restarted at this head", and `checks_again.restart_head(finding)` reads both shapes of a restart row's finding (a plain head, or an object with `commit`, `rerun`, `started`, `retries`).
- `checks_again.workflows_behind(repo, base, head)` is the one question "does the base have a workflow change this branch does not stand on". The wait (`activities._restart`, called from `_settle`) restarts once per head when it says yes, in place of the re-run, and only for the checks a reopen starts (`checks_again.reopen_starts`, `code_hosts.REOPEN_EVENTS`).
- `GitHub._standing` leaves out the check runs of a workflow run that a newer run of the same workflow, event and branch or tag took the place of. So every read of a commit's checks already says how they stand after a restart; no reader works that out itself. `CodeHost.workflow_runs(repo, sha)` lists a commit's workflow runs.
- The wait's restart is a `remedy_applied` event with remedy `restart_checks`: because "<checks> failed/stopped on <sha>, and <base> has workflow changes this branch lacks", did "closed and reopened pull request #N, so its checks start from the workflow files <base> has now". A person's press of Restart checks has its own event, `pull_request_checks_restarted`, and no `remedy_applied`.
- The admin Decisions page (`console/src/features/admin/Decisions.tsx`) names every `remedy_applied` not made by the planner "The Task Manager", the wait's re-runs and restart included. The task policy page words the setting as "Restart a pull request's checks" (`console/src/features/config/remedies.ts`).

## What `fix/limit-is-the-repos` added (merged before you; read its code first)

- A check's time limit that is too low is the repo's. `planner/check_limits.py` is the one place that says which repos have one and who waits on it (`of_repos`), from the tasks' own records and the base's repair rows, with no table of its own. What needs the operator lists it once per repo (action `raise_check_limit`, label "Raise the time limit"), and its button files one issue through `planner/goal_issue.py`, which the failing-base fix task now shares.
- `failures.CAUSES["check_limit_low"]` now has lift `WAIT`, and it is no longer in `failures.CHECK_ASKS`. `rules._limit_low` decides it (called first from `rules._check_stopped`): the planner holds the task (kinds `check_limit_low`, or `check_limit_raising` while the issue that raises it is open), and `check_limit_raised` sends it back with `review` once the default branch has workflow commits its pull request does not stand on, once for those commits. `Decision.finding` carries those commits to the ledger row, and `drive.UNCOUNTED_SITUATIONS` has `check_limit_raised`.
- `rules.Facts` gained `limit_issue` and `workflows_behind`, filled by `Supervisor._limit_facts` in `supervisor/loop.py`, which asks the code host only when the default branch's head or the pull request's head moved, and reads a base's workflow commits once per pass.
- `said.limit_too_low(check, limit_seconds, usual_seconds)` is the one wording of a low limit (`{limit_low}` in `said.KINDS`). The sentence no longer says how often the check stopped.
- `checks_again.workflow_key(commits)` names a set of the base's workflow commits; a wait's restart row keeps it (`restarted_for`), and the wait restarts a check stopped at a low limit once more at a head for a new set (`activities._restart(..., for_limit=True)`). `checks_again.workflows_behind` takes `read` (commits already read) and `host`.
- `actions.waits_on_operator` treats any stopped-check cause whose lift is `WAIT` as waiting on Muxxy, not on the operator.
- New event type `check_limit_raise_started` (version 1).

## Decisions already made (do not reopen; if one cannot be built, stop and say why)

1. **The console reads no conclusion.** `Checks.tsx` draws each check from `ended`, with the server's words for why it stopped (the sentence `said.py` gives for a stop: its reason, its time limit). The server serves that sentence on each check of the pull checks answer; the console holds no table of stop words. Passed, skipped and neutral read as now. Then extend the source test that fails a file reading a check's conclusion outside `code_hosts/` (`tests/test_check_endings.py`) to the console's source, with the `console_source` mark, and remove `conclusion` from the answer if nothing reads it (a field is removed in a later pull request once no running code reads it: say which you did and why).
2. **The pull checks answer lists stopped checks apart from failed ones**, and its `state` says `stopped` when checks stopped and none failed, from the one function that sums a commit's checks (`code_hosts.checks_state`, which tells them apart since an earlier pull request). The tab's label and the live line under the path's waiting step say "stopped" for it.
3. **The board and the issue rows**: `pull_request_view` and the console's type know `stopped` and `replaced`. A stopped check's badge is not red. The board's sentence for a stop comes from the server (`board.py`, which already says "A check stopped"), and `GoalBoard.tsx` stops matching sentence words with a regular expression: it shows the server's line when the server sends one for that state. Find what the regular expression protected against and keep that behavior by data.
4. **The settings text for `rerun_checks`** says what it does now: how many times a failed check is run again before a fix run, that a stopped check is started again once at each commit, and that 0 turns both off. If the server lists the remedies with their text (`GET /v1/supervisor/remedies` exists and the console does not call it), prefer one source for the text and say in your report why you did or did not move it.
5. **Readers that count**: a stopped check is not a failed check in a model's record (`tasks/performance.py`) or a lesson (`planner/lessons.py`). Confirm each with a test; change them only where they count a stop as a failure.
6. **Every other place** that shows a check's state: search `console/src` and `src/meta_harness/planner` for the states and for "failed" beside "check", and list each place in your report with what it says for a stop after this change.
7. **A failing default branch offers a fix task only when some check is the code's to fix.** The goal's need for a failing base (`fix_base` in `planner/actions.py`; drawn in `console/src/features/goals/needActions.tsx` and `needCommands.ts`) shows "Rerun checks" when its checks can run again and always shows "Fix it". Since the base's repair keeps what `failures.of_check` said of each check on its row (`base_repair.for_fix_run`), the need says whether any check is for a fix run, decided in `planner/actions.py` and served as a fact of the need. The console shows "Fix it" only then, and the command palette and the spoken command follow the same fact. For a base whose every unpassed check stopped and is not the code's, the first button is "Rerun checks" and the second opens the stopped check's page on the code host. Read what the base repair's pull request (subject starts `fix/base-check-owners:`) already did here before you change anything, and keep its facts' names.

## Added after `fix/limit-is-the-repos` (in scope for you)

- A task that waits for its repo's time limit (`failures.check_stop(task) == failures.CHECK_LIMIT_LOW`, lift `WAIT`, owner planner) shows on the Board in Stopped, labeled "A check stopped" (`planner/board.py` `says`, and `place`/`shown_of`). Muxxy holds it and sends it back itself, so the Board should say what it waits for, as the task's page does (`said.KINDS` `check_limit_low` and `check_limit_raising`), and place it as the Board places a task that waits on something Muxxy watches (`held_by_system` / `waits_outside`), through the one function that decides that, not a second test of the cause in the Board.

## Out of this pull request

The task's path and terminal (done). How a check's failure is routed.

## Tests to add, at least

- `Checks.test.tsx`: a check stopped at its time limit, a canceled one, a lost runner, a failed one, a skipped one; the tab label for each state.
- `GoalBoard.test.tsx`: the badge and line for `stopped` and `replaced`.
- The server: the pull checks answer for a stop alone, a stop with a failure, and each check's sentence; `pull_request_view` for both event versions.
- The extended source test.
- `tests/outbound/test_fixed_strings.py`, `tests/planner/test_needs.py`, `tests/test_shown.py`, `console/src/saidRules.test.ts` still pass.
- In `console/`: `npm ci`, `npm test`, `npm run build`.

In your report, give each new or changed sentence in full, and say which screen shows it, so the reviewer can look at each in the browser.
