# Checks and fix rounds: each check runs once, and each failure goes to its owner

## Why

On 2026-12-14 GitHub stopped the console check of pull request #1675 at its 10-minute time limit, twice. GitHub
said so: the check ended `cancelled`, with the note "The job has exceeded the maximum execution time of 10m0s".
Muxxy read the stopped check as a failed one. It sent a fix run, which was told the check "gave no output". The
fix run changed nothing and said the check may have hit a timeout. Muxxy recorded "review unresolved", said the
review still had findings when no review had run, and sent another fix run on the same model.

The limit is 20 minutes now. The same steps would follow any check that stops: a canceled run, a lost runner, a
workflow that never starts.

The same day two fix rounds each ran the repo's whole test suite in the sandbox, for 13 to 14 minutes. The repo's
own checks run that suite on every push.

Both come from one gap. Muxxy has two questions about a pull request's checks: who runs a check, and whose is its
failure? A run's own failure has one answer. `failures.of_run` says whose a failed run is (Muxxy's, the provider's
or the work's) and the next step, and `failures.CAUSES` says what each recorded cause of a stopped task comes to.
A check and a fix round have no such answer:

- **Who runs a check is said four ways.** The coding prompt leaves the whole suite to the repo's own checks, unless
  an acceptance check names it. The planning prompt lets an issue name it. The fix prompt runs every acceptance
  check in every round. Only the review is told what the code host already ran (`review-checks-passed.txt`).
- **A check is passed or not, and nothing more.** Nine files outside `code_hosts/` read a check's conclusion
  themselves, and they disagree. `base_failures.failing` counts a canceled check as no failure. `wait_checks`
  counts it as one, and that sends a fix run.
- **Each answer was added where its case was seen.** The base fails the check too (`base_failures.py`). GitHub
  Actions is down (`outside.py`). The checks never started (`restart_checks`). A later merge canceled a deploy
  (`_merge_runs`). They are four answers to whose a failure is, in four places. The wait for a pull request's
  checks, the one that sends a model, never got the answer for a stopped check.
- **Three waits start a check again, each in its own way**: `_rerun_flaky` for a pull request, `_rerunning_merge`
  for a merge commit and `base_repair._rerun` for the base. A pull request's check gets one re-run for the task,
  whatever stopped it. The first stop used it up, and the second went to a model.
- **A fix round's cause is recorded and not read.** The run workflow records 42 kinds of ending, and `CAUSES`
  knows 9. No file of `supervisor/` names `fix_changed_nothing`, so the rule that took it was the one for any
  `review_unresolved` task: "its review still has findings".

## What we want

The flow:

1. A run tests what it changed. The repo's own checks run the whole suite, once.
2. A check ends. The code host says how: passed, failed or stopped, and why.
3. One function says whose failure it is and the next step.
4. Whoever owns that kind of failure takes it. Each owner exists today.
5. A fix round ends. It records its cause, and the Task Manager decides from the cause.
6. Every page says what happened, in the same words.

- **Each check has one runner.** One fact says what a repo's own checks run on a pull request. Repo health already
  reads the base's checks (`repo_health.py`). The planner, the coding run, the fix run and the review are each
  told it, as the review is now (`review-checks-passed.txt`, `review-checks-run.txt`).
  - The planner narrows each acceptance check to what the task changes, as `fix-issue.txt` says for a tracker
    issue.
  - A coding run and a fix round run the tests of what they changed, and a fix round runs what it was asked to
    fix. Neither runs again what the repo's own checks run.
  - A repo with no checks of its own has no other runner. There the run runs its acceptance checks itself, as a
    review does now.
- **The code host says how a check ended.** `CheckRun` says it ended passed, failed (one of its own steps failed)
  or stopped (it did not finish: canceled, timed out, stale, never started). A stopped one carries the host's
  reason, and its time limit when the limit stopped it. The GitHub adapter reads these from the conclusion and
  the check's annotations. No file outside `code_hosts/` reads a conclusion: `PASSING_CONCLUSIONS` and
  `HEALTHY_CONCLUSIONS` go, and a test fails a file that reads one.
- **`failures.of_check` answers for a check that did not pass**, beside `of_run`, with the standard library only,
  so the workflow, the activities and the Task Manager all call it. Its caller gives it what is known: how the
  check ended, whether the base fails it too, whether GitHub Actions is down, whether a newer commit holds the
  check, how often it was started again at this commit, and how long it usually takes. The planner already reads
  each check's usual time for Repo health (`usual_seconds` in `planner/service.py`): its last run on the default
  branch, or before a merge when the default branch skipped it.

  | How the check ended | Whose | What happens |
  | --- | --- | --- |
  | Failed, and the base fails it too | The base's | The base's repair has it, as now |
  | Failed | Not known, then the work's | One re-run for the task, as now. Then a fix run, with the log |
  | Stopped while GitHub Actions is down | An outside system's | The task waits for Actions |
  | Canceled because a newer commit's run replaced it | Nobody's | Nothing starts and nobody is asked. The same check on the newer commit decides, as now for a merge commit |
  | Stopped for another reason: a lost runner, stale, never started, canceled by a person | Not known, then an outside system's | Started again. Stopped again: a person is asked, with the host's reason |
  | Stopped at its time limit, and the limit is under twice its usual time | A setting's | Started again. Stopped again: the repo's limit is too low |
  | Stopped at its time limit, and the limit is twice its usual time or more | The work's | Started again. Stopped again: a fix run, told the limit, the usual time and the step that was running |
  | Stopped at its time limit, and it has no usual time | Not known | Started again. Stopped again: a person is asked, with the limit and the step that was running. No fix run starts by itself |

  A newer commit's run replaced a check when the host's reason says so, or when the pull request's head or the base
  has moved past the commit. A new check has no usual time, and neither does one that every read found skipped.

- **The three waits share it.** `wait_checks`, `wait_merge_checks` and `base_repair.look` keep what differs: which
  commit they read, and that an older commit of the base is never run again. They call `of_check` and one function
  that starts a check again and records it, as `_record_rerun` does. A stopped check's start is counted for its
  commit, apart from the one re-run a failed check gets for the task.
- **Starting again picks up the repo's workflow files.** GitHub re-runs a run with the workflow file it started
  with. So when a workflow file on the base has changed since the run began, starting again is `restart_checks`,
  which closes and reopens the pull request. Otherwise it is the re-run of the failed jobs.
- **A limit that is too low is the repo's, like a failing base.** What needs the operator lists it once for the
  repo, however many tasks wait, with the check, its limit and its usual time (a new action in
  `planner/actions.py`). Its first button starts the one task that raises the limit, as a failing base gets one
  fix task (`planner/base_fix.py`). That task's change to a workflow file is approved as any other is. Each
  waiting task's checks start again once the change is on the base.
- **A fix run starts only for a failure that is the work's**, and its prompt says what is known. No prompt says a
  check "gave no output".
- **Every ending has a cause.** Each kind the run workflow records with `_because` is in `failures.CAUSES`, or in a
  list of the endings that are not stops, such as `merged`. A test fails a kind in neither.
- **The Task Manager decides a `review_unresolved` task from its cause** (`failures.of`). The rule that says a
  review still has findings is for a review that left findings.
- **A fix round asked only for checks that changes nothing** starts those checks again, and their result decides.
  Passed: the review runs. Failed the same way: a stronger model tries once (`fix_again`), told what the first fix
  run found. Then a person is asked, with the fix run's own answer. Nothing starts the task over.
- **The model that reads an unknown failure** (`diagnose.py`) is asked only about a cause the table lacks.
- **The words say what happened.** "Console web app stopped at its 10-minute time limit. Muxxy started it again.",
  where the task's path says "Checks failed" now. "Sent back for its review" shows only when a review ran. The
  sentences are kinds in `said.py`.
- **A deploy runs old and new code side by side.** The new facts on `pull_request_checks` and `merge_checks` are a
  new version of each event, a changed step of the run workflow goes behind `workflow.patched`, and a prompt that
  takes a new value is a new prompt beside the old one.
- **The design doc gets the rule** under Friction rules: a model is sent only a failure that is the work's.

## Decisions

- **The whole suite is the repo's own checks' to run, even when an acceptance check names it.** They run it on
  every push, and a failure there comes back to a fix run with its log.
- **A failed check keeps its one re-run before a fix run.** A re-run costs minutes and no money. A model run for a
  failure by chance is the mistake this spec removes.
- **A stop at the time limit is not always the repo's.** A change can make a test hang. How long the check usually
  takes tells the two apart, and a fix run is sent only for a hang.
- **Twice the usual time is the line.** A limit under twice a check's usual time leaves no room for a slow runner,
  so a stop there is the limit's. Pull request #1676 set the console check's limit at 20 minutes, twice its longest
  run. With no usual time nothing says the change is at fault, so a person decides and no fix run starts.
- **A check a newer commit replaced is nobody's failure.** A deploy that a later merge cancels is left alone now,
  and a push cancels the checks of the commit before it. Starting one again would run old code.
- **No new tool for the agent.** A fix run that finds nothing to change is read from its ending, and its answer is
  kept for the next model and for the person.
- **`review_unresolved` stays one status.** The cause beside it decides, so no table, event or page learns a new
  status.

Paths: src/meta_harness/supervisor, src/meta_harness/code_hosts, src/meta_harness/run_service,
src/meta_harness/planner, src/meta_harness/said.py, config/prompts, console/src/features/tasks, tests,
docs/technical-design.md

## Tests

- The planning prompt asks for acceptance checks narrowed to what the task changes.
- A coding run's and a fix round's prompt, for a repo with checks of its own: each names them and leaves the whole
  suite to them. For a repo with none: each says to run the acceptance checks.
- `of_check`: one test for each row of the table.
- The GitHub adapter reads a canceled check whose annotation names its time limit as stopped at that limit.
- December 14, as a workflow test: a check stops, is started again and fails for a reason, a fix run pushes, and
  the check stops again. It is started again, no fix run starts, and no status says a review has findings.
- A check stopped twice at a limit under twice its usual time: no fix run starts, and the need is listed once for
  the repo.
- A check stopped twice at a limit of twice its usual time or more: the fix run's prompt names the limit, the usual
  time and the step that was running.
- A check stopped twice at its limit with no usual time: no fix run starts, and a person is asked.
- A check canceled because a newer commit's run replaced it: nothing starts and nobody is asked.
- A fix round asked only for checks that changes nothing: the checks start again, and the review runs when they
  pass.
- A source test fails a file outside `code_hosts/` that reads a check's conclusion.
- A source test fails a `_because` kind that is in neither `CAUSES` nor the list of endings that are not stops.
- The recorded histories replay, and a history of the new path is recorded.

## Status of the build

Every part has merged to main and deployed. Each row says which part of "What we want" a pull request built, so the
whole stack can be checked against this spec.

| # | Pull request | Merge commit | What it built, against "What we want" |
| --- | --- | --- | --- |
| 1 | PR #1678 | `3abf6e62` | The code host says how a check ended: `CheckRun.ended` is passed, failed or stopped, with `stop`, `reason` and `limit_seconds` (`check_endings.py`). No file outside `code_hosts/` reads a conclusion. |
| 2 | PR #1681 | `3c418774` | `failures.of_check` answers for a check that did not pass, one row of the table each. The wait for a pull request's checks starts a stopped check again and sends it to its owner. Only a failure of the work gets a fix run. |
| 3 | PR #1682 | `a5f88905` | Each check has one runner. The planner, the coding run, the fix run and the review learn what the repo's own checks run. A run tests what it changed. |
| 4 | PR #1686 | `436b6031` | The three waits share it: the base's repair and the wait for a merge commit's checks call `of_check` and the one restart (`checks_again.py`). |
| 5 | PR #1689 | `8d0f72c7` | Every reader of a commit's checks tells a stopped check from a failed one (`failures.unpassed`, `code_hosts.checks_state`). The Task Manager starts a stopped one again. |
| 6 | PR #1690 | `b3c3868b` | Starting again picks up the repo's workflow files: a close and reopen when the base has a workflow change the branch lacks. |
| 7 | PR #1691 | `1098b7c8` | A limit that is too low is the repo's (`planner/check_limits.py`). It is listed once per repo and raised by one task. Then each waiting task's checks start again. |
| 8 | PR #1692 | `0c7b35c6` | Every ending has a cause (`CAUSES`, `RECORDS_CAUSE` or `NOT_STOPS`), and the diagnosing model is asked only about a cause the table lacks. |
| 9 | PR #1693 | `836b3d9d` | The Task Manager decides a `review_unresolved` task from its cause. "Its review still has findings" is said only for a review that left some. |
| 10 | PR #1694 | `74b26818` | A fix round asked only for checks that changes nothing starts those checks again, and their result decides (`checks_still_fail`). |
| 11 | PR #1696 | `503a6a10` | `fix_again`'s fix runs run on a pair routed at the complex tier, and its first fix run is told every earlier round, checks rounds included. A fix run that changes nothing says why. |
| 12 | PR #1697 | `3f31f223` | The words say what happened on the task's path: "Console web app stopped at its 10-minute time limit. Muxxy started it again." "Sent back for its review" shows only when a review ran (`back_to_checks`). |
| 13 | PR #1699 | `cca59bb4` | Every page says what happened, in the same words. The Checks tab, the Goal Board, the Repos page, the task policy settings and the help each tell a stopped check from a failed one. |
| 14 | PR #1698 | `eeeb8086` | Muxxy sends a model only a failure that is the work's, for a failed task too. `rules._failed` decides from the cause first. A cause a person or a wait lifts never gets a stronger model (`failures.stronger_serves`). No prompt says a check "gave no output". |
| Docs | PR #1700 | | The design doc says what parts 11 to 14 built. Parts 1 to 10 updated it in their own pull requests. |

Beside the spec, PR #1695 (`747a745d`) cut the wait for this repo's own checks from 13 to 20 minutes to about 6. It
runs the tests, the end-to-end check and the console check in parts side by side. The coverage report reads the
coverage the test run records, and the sandbox check runs only for a change to what it proves.

### Each test the spec asks for

| Test | Where |
| --- | --- |
| The planning prompt asks for acceptance checks narrowed to what the task changes | `tests/planner/test_planning_prompt.py`, PR #1682 |
| A coding run's and a fix round's prompt name the repo's own checks, or say to run the acceptance checks when there are none | `tests/run_service/test_own_checks.py`, PR #1682 |
| `of_check`: one test for each row of the table | `tests/supervisor/test_check_owners.py`, PR #1681 |
| The GitHub adapter reads a canceled check whose annotation names its time limit as stopped at that limit | `tests/run_service/test_github_check_endings.py`, PR #1678 |
| December 14, as a workflow test | `tests/run_service/test_review_loop.py`, `test_december_14_...`, PR #1681 |
| A check stopped twice at a limit under twice its usual time: no fix run, the need listed once for the repo | `tests/planner/test_check_limits.py`, PR #1691 |
| A check stopped twice at twice its usual time or more: the fix run's prompt names the limit, the usual time and the step | `tests/run_service/test_review_loop.py`, PR #1681 |
| A check stopped twice at its limit with no usual time: no fix run, a person is asked | `tests/run_service/test_review_loop.py`, PR #1681 |
| A check a newer commit's run replaced: nothing starts and nobody is asked | `tests/supervisor/test_check_owners.py` and `tests/run_service/test_base_repair.py`, PR #1681 and PR #1686 |
| A fix round asked only for checks that changes nothing: the checks start again, and the review runs when they pass | `tests/run_service/test_fix_changed_nothing.py`, PR #1694 |
| A source test fails a file outside `code_hosts/` that reads a check's conclusion | `tests/test_check_endings.py`, PR #1678; `console/src` added by PR #1699 |
| A source test fails a `_because` kind in neither `CAUSES` nor the endings that are not stops | `tests/supervisor/test_every_ending.py`, PR #1692 |
| The recorded histories replay, and a history of the new path is recorded | `tests/run_service/test_replay.py`, each part with a workflow change (PR #1694, PR #1696) |

### Left for later

Found while building, none of it in "What we want":

- **Same failure, same head.** A sent-back task's new workflow may ask a fix for the same failure at the same head. It then stores no new `pull_request_checks` event, since the event's id comes from the head and the outcome. So later fix runs in that workflow don't hear of that round. A `pull_request_summary` version 3 that records each fix round's request would close it.
- **Pinned tasks.** For a pinned task, `fix_again`'s words ("routed to the complex tier") are not true.
- **Old wording that remains:**
  - A merge resume still writes `back_to_review`.
  - The path's "Waiting for the pull request's checks" step says "The review starts when they pass", even when a review stands.
  - The admin Decisions page shows the wait's runs of checks as decided by "The Task Manager".
- **Stopped checks on the default branch.** The Repos page and the repos marker still call a stopped default-branch check failing (`repo_health._with_host`).
- **The held task's badge.** A task held for its repo's time limit shows the status badge "Review unresolved", which every page shares (`shown.of_task`).
- **Restoring a set-aside task.** `planner/aside_api.restart` restores any set-aside failed task on the complex tier, whatever its cause. A person presses it.
- **`check_limit_low` on a failed task.** `planner/check_limits.py` lists only `review_unresolved` tasks, so a failed task that recorded `check_limit_low` would have nothing to end its wait. None records it today.
- **`checks_still_fail` and the default branch.** That cause does not wait for the default branch to move: a person presses Retry.
- **Old fields still served.** `conclusion` stays on the checks route for console pages loaded before PR #1699, and a later pull request removes it.
- **Small duplicates:**
  - Three callers of `explain.diagnose` each work out the review-clean situation.
  - The checks route and `sweep._record_checks` each turn `pulls.INHERITED` into `passed`.
