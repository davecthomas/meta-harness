# Brief: the fix-again remedy's fix runs use a stronger model and are told what earlier fix runs found

First read `docs/specs/whose-failure-handoff/build-rules.md` and follow it. Then:

    git fetch origin && git checkout -b VL-16183-fix-again-stronger origin/main

Commit subject: `fix/fix-again-stronger: the fix-again remedy's fix runs use the stronger model it promises, and its first fix run is told what earlier fix runs found`

## The problem

The spec: "Failed the same way: a stronger model tries once (`fix_again`), told what the first fix run found."

Today (check against the code as it is now):

- The remedy `fix_again` (`supervisor/remedies/stronger.py`) says it sends a task "back for another review, its fixes on the complex tier", and the Task Manager's sentence says "Muxxy gives it one more set of fix rounds on a stronger model." It drives the task with complexity `high`, which becomes the floor `complex` (`run_service/task_activities.py`).
- That floor is read only where a first run is routed (`workflows._route`, called from the run loop and from parallel attempts). A sent-back task goes through `workflows._resume`, which builds its loop with `state.author`: the pair of the last coding run (`resume_activities.author_of`). `_fix` runs every fix on `loop.author`. So the fix rounds of `fix_again` run on the same model that already failed, and the sentence is false.
- The new workflow counts fix rounds from zero, and `earlier_rounds.read` returns nothing for a first round. So the first fix run of `fix_again` is told nothing of the rounds before it.
- `earlier_rounds.rounds` knows only rounds a review asked for. A round asked by failed checks is not in it. (The pull request before this one records the answer of a fix round that changed nothing; read what it added first.)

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

## What `fix/limit-is-the-repos` added (merged before you; read its code first)

- A check's time limit that is too low is the repo's. `planner/check_limits.py` is the one place that says which repos have one and who waits on it (`of_repos`), from the tasks' own records and the base's repair rows, with no table of its own. What needs the operator lists it once per repo (action `raise_check_limit`, label "Raise the time limit"), and its button files one issue through `planner/goal_issue.py`, which the failing-base fix task now shares.
- `failures.CAUSES["check_limit_low"]` now has lift `WAIT`, and it is no longer in `failures.CHECK_ASKS`. `rules._limit_low` decides it (called first from `rules._check_stopped`): the planner holds the task (kinds `check_limit_low`, or `check_limit_raising` while the issue that raises it is open), and `check_limit_raised` sends it back with `review` once the default branch has workflow commits its pull request does not stand on, once for those commits. `Decision.finding` carries those commits to the ledger row, and `drive.UNCOUNTED_SITUATIONS` has `check_limit_raised`.
- `rules.Facts` gained `limit_issue` and `workflows_behind`, filled by `Supervisor._limit_facts` in `supervisor/loop.py`, which asks the code host only when the default branch's head or the pull request's head moved, and reads a base's workflow commits once per pass.
- `said.limit_too_low(check, limit_seconds, usual_seconds)` is the one wording of a low limit (`{limit_low}` in `said.KINDS`). The sentence no longer says how often the check stopped.
- `checks_again.workflow_key(commits)` names a set of the base's workflow commits; a wait's restart row keeps it (`restarted_for`), and the wait restarts a check stopped at a low limit once more at a head for a new set (`activities._restart(..., for_limit=True)`). `checks_again.workflows_behind` takes `read` (commits already read) and `host`.
- `actions.waits_on_operator` treats any stopped-check cause whose lift is `WAIT` as waiting on Muxxy, not on the operator.
- New event type `check_limit_raise_started` (version 1).

## What `fix/fix-changed-nothing` added (merged before you; read its code first)

- A fix round asked only for failed checks that changes nothing no longer ends the loop: the next wait runs those checks once more at the same head (`ChecksRequest.again`, `_Loop.again`, behind the patch `fix-changed-nothing-checks-again`). Failed again, the loop ends `review_unresolved` with the cause `checks_still_fail` (facts: `round`, `checks`, `asked`).
- The Task Manager decides that cause apart from findings (`rules._parked`, `_still_fail`): `fix_again` once (`checks_still_fail_fix_again`), then a person. Nothing starts it over (`failures.KEEPS_WORK`). So `fix_again` now runs for two causes: a review's findings and checks that still fail. Both must get the stronger pair, and both first fix runs must be told the earlier rounds.
- Every fix round's summary is recorded as `pull_request_summary`; version 2 adds `changed` (false for a fix run that pushed nothing). `fix_changed_nothing` records `asked` (`checks`, `findings`, `security` or `conflict`). These are what decision 5 reads: the answer of a fix run that changed nothing is the summary marked `changed: false`.
- `moves.holds`: a cause that a move of Muxxy's own lifts holds once that move has used its tries, so YOLO presses no plain Retry after the stronger model tried.
- In scope for you: the fix prompt must ask a fix run that changes nothing for a request to say why in its summary (for a failed check: which check, and what outside this change makes it fail). I read `config/prompts/fix-v5.txt` on 2026-12-15: its summary rule asks only "what you changed for each request, and which checks you ran and how they ended", so a run that changes nothing is not asked for its reason. Only `fix-check-on-base.txt` asks for one. Add the sentence the way the repo's prompt rule allows (same values: the text may change; other values: a new prompt beside it, `tests/prompt_values.json`). The person is told "The fix run's answer is in the pull request's description." (`said.KINDS["checks_still_fail"].more`), so that answer must be there. A prompt's values do not change once merged; changed text with the same values is allowed.
- The walk and compare scripts with the new shape are in `docs/specs/whose-failure-handoff/scripts/` (`walk.py`, `compare.py`, `asknew.py`).

## Decisions already made (do not reopen; if one cannot be built, stop and say why)

1. **A sent-back task whose floor is above the tier of the pair that wrote its work has its fix runs written by a pair routed at that floor.** `_resume` asks the router (the same `_route` and `record_route` the run loop uses, with no second routing rule) and the loop's fix author is that pair. The review still runs as reviews do (a model other than the author where the policy says so: read how the reviewer is chosen and keep that rule true for the new fix author). When routing gives nothing stronger (no candidate at that tier, a ceiling below it, no key), the loop goes on with the pair it had and the record says so; it never fails the task for this.
2. **This is a new step in the workflow for a resumed task, so it goes behind `workflow.patched`** with an id of its own. A workflow from before the deploy replays as it ran. Record a history of the new path.
3. **What the remedy says is what happens.** After this, `stronger.py`'s docstring, `did` and `next`, the rule's sentence and the design doc are true. If a case remains where the model does not change (decision 1's fallback), the remedy's record says which model ran.
4. **The first fix run after a send-back is told the earlier rounds of this pull request.** `earlier_rounds.read` answers from what is recorded since the pull request opened, whatever the new workflow's own round number is; it returns nothing only when no earlier round exists.
5. **A round asked by failed checks is a round.** `earlier_rounds` includes it: what it was asked for (the checks by name) and what its fix run said, including a fix run that changed nothing. One list of rounds, in order, for rounds a review asked for and rounds checks asked for. The templates gain what they need as new prompt files beside the old ones when a value changes (`tests/prompt_values.json`).
6. **The cap on that block stays** (the newest rounds are kept).

## Out of this pull request

The model a retry of a failed task uses (`retry_stronger`), which already routes. The console.

## Tests to add, at least

- A task sent back by `fix_again`: its fix runs' pair is the one routed at the complex tier, the route is recorded, and its attempts name that pair.
- Routing gives nothing stronger: the loop goes on with the pair it had, and the record says so.
- The reviewer rule still holds for the new fix author.
- The first fix run after a send-back is told the earlier rounds, including a round asked by checks whose fix run changed nothing, with its answer.
- A task sent back for another reason (floor not above the author's tier) keeps its author, and no route is asked.
- A workflow from before the change replays as it ran; a history of the new path is recorded and replays.
