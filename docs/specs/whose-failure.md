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
