# Brief: the task's path says what happened to a check

First read `docs/specs/whose-failure-handoff/build-rules.md` and follow it. Then:

    git fetch origin && git checkout -b VL-16183-path-words origin/main

Commit subject: `fix/path-words: the task's path says which check stopped and that Muxxy started it again, and "Sent back for its review" shows only when a review ran`

## The problem

The spec: "The words say what happened. 'Console web app stopped at its 10-minute time limit. Muxxy started it again.', where the task's path says 'Checks failed' now. 'Sent back for its review' shows only when a review ran. The sentences are kinds in `said.py`." And: "Every page says what happened, in the same words."

What the server records now (read the merged code): the wait for a pull request's checks starts a stopped check again and records it as a remedy (`start_checks`, a `remedy_applied` event written through `run_service/checks_again.py`, during the wait and before the wait's own event). When the wait ends on a stop, `pull_request_checks` version 2 has the state `stopped` with the cause and each stopped check (name, stop, reason, limit_seconds, usual_seconds, step, started), or `replaced` with the new head. `merge_checks` has a second version too. The task then ends with the cause as its kind, and its status event carries the server's sentence (`said.served`).

What the console shows (check each in the code as it is now):

- `console/src/features/tasks/path.ts`: `CHECKS` maps only passed, failed, pending, none and missing, so `stopped` and `replaced` show the bare title "Checks". `mergeChecksTitle` prints the state word. A remedy is a note under the newest step: "Unstuck: {did} (try n of N). Next: {next}", whatever the remedy, and it reads only `did`, `try`, `of`, `next`.
- `path.ts` titles a send-back "Sent back for its {action} by the Task Manager". For the action `review` that is false when the last review passed at the pull request's head: the resumed workflow keeps that verdict and only the checks run again (`workflows._resume`, `standing`).
- The server says the same false thing in two places: the status kind `back_to_review` ("Its checks and a review come next.") is written for every resume, and the review remedy's `did` and `next` (`supervisor/remedies/drive.py`: "sent it back for another review", "its checks and review run again, and a fix run fixes what they find").
- `PARKED` in `path.ts` titles a task a stopped check ended "Review unresolved", and `console/src/features/tasks/TaskFailure.tsx` says "The review loop ended without a clean review".
- `console/src/terminal.ts` prints "checks stopped" with no check and no reason.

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
- The console shows `remedy_applied` on the task's path as "Unstuck: <did>. Next: <next>" (`console/src/features/tasks/path.ts`), so the wait's restart shows there today in those words. `pull_request_checks_restarted` is shown nowhere in the console: a person's press leaves no line on the path.

## What `fix/limit-is-the-repos` added (merged before you; read its code first)

- A check's time limit that is too low is the repo's. `planner/check_limits.py` is the one place that says which repos have one and who waits on it (`of_repos`), from the tasks' own records and the base's repair rows, with no table of its own. What needs the operator lists it once per repo (action `raise_check_limit`, label "Raise the time limit"), and its button files one issue through `planner/goal_issue.py`, which the failing-base fix task now shares.
- `failures.CAUSES["check_limit_low"]` now has lift `WAIT`, and it is no longer in `failures.CHECK_ASKS`. `rules._limit_low` decides it (called first from `rules._check_stopped`): the planner holds the task (kinds `check_limit_low`, or `check_limit_raising` while the issue that raises it is open), and `check_limit_raised` sends it back with `review` once the default branch has workflow commits its pull request does not stand on, once for those commits. `Decision.finding` carries those commits to the ledger row, and `drive.UNCOUNTED_SITUATIONS` has `check_limit_raised`.
- `rules.Facts` gained `limit_issue` and `workflows_behind`, filled by `Supervisor._limit_facts` in `supervisor/loop.py`, which asks the code host only when the default branch's head or the pull request's head moved, and reads a base's workflow commits once per pass.
- `said.limit_too_low(check, limit_seconds, usual_seconds)` is the one wording of a low limit (`{limit_low}` in `said.KINDS`). The sentence no longer says how often the check stopped.
- `checks_again.workflow_key(commits)` names a set of the base's workflow commits; a wait's restart row keeps it (`restarted_for`), and the wait restarts a check stopped at a low limit once more at a head for a new set (`activities._restart(..., for_limit=True)`). `checks_again.workflows_behind` takes `read` (commits already read) and `host`.
- `actions.waits_on_operator` treats any stopped-check cause whose lift is `WAIT` as waiting on Muxxy, not on the operator.
- New event type `check_limit_raise_started` (version 1).

## Decisions already made (do not reopen; if one cannot be built, stop and say why)

1. **The console holds no table of why a check stopped.** Every sentence about a check comes from the server, worded by `said.py` kinds, through the paths the console already draws server sentences from: a status event's `said` (`sayServed`), and a remedy's own words. Read `console/src/said.ts` and `src/meta_harness/said.py` `served` first.
2. **A start is a step of its own on the path**, kind checks, where the stop happened in time: "Console web app stopped at its 10-minute time limit. Muxxy started it again." The server writes both halves from one `said.py` kind when it records the start (`checks_again.record`'s callers), with the names and the limit worded by `said.CHECK_WORDS`; the commit stays in the ledger's finding and out of the sentence. The console shows a remedy the wait wrote for checks (`start_checks`, `rerun_checks`, and the run-again after a fix round that changed nothing) as that step, from the remedy's own words, and keeps "Unstuck: ..." for the Task Manager's remedies. It tells them apart by the event's `remedy`, which it does not read today.
   - `planner/repo_health.py` counts re-runs by splitting the `rerun_checks` remedy's `because` on the words " failed on ". Words that code parses cannot change freely: give that count data to read (the checks by name, as the ledger's finding holds them, or a field the event already has), and then word `rerun_checks` the same way as the start.
3. **A checks step for `stopped`** is titled from the cause, with each check and why it stopped, from server words: the status event that ends the task carries the sentence, and the path shows that sentence once, on the step where the task stopped, with no second step repeating it. Its tone is the plain one, not the red one: a stop is not the work's failure. **`replaced`** says a newer commit's checks took over. The same for the merge commit's step. A state the console does not know still shows as now.
4. **"Sent back for its review" shows only when a review ran.**
   - Server: a resume that keeps a clean verdict writes a status kind of its own, whose sentence says the review passed at this commit and only its checks run again; `back_to_review` is for a resume that will review. This changes only what a status write says, so recorded histories replay; say so in a comment as the workflow does elsewhere for data-only changes, and prove it with the replay test. The review remedy's `did` and `next` say which of the two happens (the Task Manager knows whether a clean review stands at the head: `Facts.clean_review`).
   - Console: a send-back with the action `review` is titled "Sent back for its review by the Task Manager" when a review follows it in the task's events, and "Sent back for its checks by the Task Manager" when none does.
5. **A task a stopped check ended is not titled "Review unresolved"**, and `TaskFailure.tsx` does not say its review loop ended without a clean review. Both take their words from the server: the card summary the Task Manager already serves for the cause (`supervisor/explain.py`), or the served sentence.
6. **The terminal** prints which check stopped and why, from the same server words.
7. **Durations and counts** in any console sentence use the helpers `path.ts` has (`span`, `spanWords`); add none.
8. **Types**: the event payloads the path reads get a TypeScript type for the fields this change reads, in the feature's `api.ts`, instead of `any`.
9. **The waits `fix/limit-is-the-repos` added read right on the path.** A task that waits for its repo's time limit, and one sent back once the default branch changed a workflow file (the Task Manager's kinds `check_limit_low`, `check_limit_raising` and `check_limit_raised`; the wait's restart for a low limit), each show as one step with the server's sentence, under decisions 1 to 5. Check each on the path with a fixture from the tests that PR added, and fix what reads wrong with server words, not a console table.

## Added after `fix/stopped-review-by-cause` (in scope for you)

That pull request made the Task Manager, the needs list, the tracker and the Board decide and word a stopped review loop from its cause (`failures.review_stop`, `failures.findings_left`, `failures.left_findings`). A stop that left no findings has the situation `review_ended_by_cause`, the Board label "Review stopped", and the moves Retry, Start over and Cancel. The console still words every such task as findings. Fix these from the server's words, never a table in the console:

- `console/src/features/tasks/path.ts` (near line 121) titles the step "Review unresolved" for every `review_unresolved` task. Only a task whose review left findings is titled so; any other takes the server's sentence for its cause.
- `console/src/components/status.ts` (near line 32): "Its review found problems that the fix runs did not solve…" is said for every `review_unresolved` task. It is true only for findings.
- `console/src/features/help/topics.ts` (near line 585): the help for a review left unresolved tells the person to read the findings and offers Merge as it is. Say what a stopped review with no findings offers too.
- `console/src/features/tasks/TaskFailure.tsx` (near line 27) heads the card "The review passed, but a conflict blocks the merge" for every passed review, and the card's summary says the pull request conflicts. Both are false for a passed review with no conflict. The server now says whether the review passed (`standing.review_passed` on the task) and words the ask (`review_clean_unmerged_stopped`, `review_clean_conflict_stopped`).
- Read the commit of `fix/stopped-review-by-cause` for the exact names, and check each line number, which will have moved.

## Out of this pull request

The Checks tab, the board's badge, the settings text and the needs list (the next pull request). How a check's failure is routed.

## Tests to add, at least

- `path.test.ts`: a first stop shows the start as its own step with the server's sentence; a stop that ends the task shows the cause's sentence once and in the plain tone; `replaced`; both versions of each event; an unknown state.
- A review send-back with a review after it, and one with none.
- The server: a resume that keeps a clean verdict writes the new kind and its sentence; the remedy's words for each case; Repo health's count of re-runs reads data.
- `terminal.test.ts`.
- The Python tests that read the console's source still pass (`tests/outbound/test_fixed_strings.py`, `tests/planner/test_needs.py`, `tests/test_shown.py`, `console/src/saidRules.test.ts`).
- In `console/`: `npm ci`, `npm test`, `npm run build`.

In your report, give each new or changed sentence in full, and say which screen shows it, so the reviewer can look at each in the browser.

## Added after `fix/fix-changed-nothing` (in scope for you)

That pull request added the cause `checks_still_fail` (a fix round asked only for failed checks changed nothing, and they still fail), the run kinds `checks_still_fail` and `fix_changed_nothing` with an `asked` fact, and `pull_request_summary` version 2 with `changed` (false for a fix run that pushed nothing). The console does not know them yet:

- `console/src/features/tasks/TaskManagerPanel.tsx` about line 83, the Merge as it is confirm: "The last review's findings stay unfixed, and the pull request merges once its checks pass." False for this cause: no review left findings, and the checks fail.
- `console/src/features/tasks/needCommands.ts` about line 68, Merge as is: "...with its review's findings left open." False for this cause.
- `console/src/features/help/topics.ts` about line 585: the Review unresolved help says Start over is offered. It never is for this cause.
- `console/src/features/tasks/summaries.ts` and `PullSummaries`, and `summaryLine` in the task's path (`path.ts` about line 558) and timeline (`Timeline.tsx` about line 125): each fix round's summary shows with no mark for a round that changed nothing. Read `changed` and say so, in the words `said.py` uses ("changed nothing").
- The Python `moves.MOVES["merge_as_is"]` text speaks of findings too. It is not served to people; make it true if you touch it.

Read every string the console shows for a `review_unresolved` task and for Merge as it is, and make each true for a stop with no review's findings: the cause decides the words, as `said.py` and `supervisor/explain.py` do.
