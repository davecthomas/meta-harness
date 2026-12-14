# Whose failure it is: a check and a fix round say it once, as a run does

## Why

On 2026-12-14 GitHub stopped the console check of pull request #1675 at its 10-minute time limit, twice. GitHub
said so: the check ended `cancelled`, with the note "The job has exceeded the maximum execution time of 10m0s".
Muxxy read the stopped check as a failed one. It sent a fix run, which was told the check "gave no output". The
fix run changed nothing and said the check may have hit a timeout. Muxxy recorded "review unresolved", said the
review still had findings when no review had run, and sent another fix run on the same model.

The limit is 20 minutes now. The same steps would follow any check that stops: a canceled run, a lost runner, a
workflow that never starts.

When something in a task's life does not succeed, Muxxy has one question: whose failure is it, and so what happens
next? A run answers it. `failures.of_run` says whose a failed run is (Muxxy's, the provider's or the work's) and
the next step, and `failures.CAUSES` says what each recorded cause of a stopped task comes to. A check and a fix
round do not:

- **A check is passed or not, and nothing more.** Nine files outside `code_hosts/` read a check's conclusion
  themselves, and they disagree. `base_failures.failing` counts a canceled check as no failure. `wait_checks`
  counts it as one, and that sends a fix run.
- **Each answer was added where its case was seen.** The base fails the check too (`base_failures.py`). GitHub
  Actions is down (`outside.py`). The checks never started (`restart_checks`). A later merge canceled a deploy
  (`_merge_runs`). They are four answers to the one question, in four places. The wait for a pull request's
  checks, the one that sends a model, never got the answer for a stopped check.
- **Three waits start a check again, each in its own way**: `_rerun_flaky` for a pull request, `_rerunning_merge`
  for a merge commit and `base_repair._rerun` for the base. A pull request's check gets one re-run for the task,
  whatever stopped it. The first stop used it up, and the second went to a model.
- **A fix round's cause is recorded and not read.** The run workflow records 42 kinds of ending, and `CAUSES`
  knows 9. No file of `supervisor/` names `fix_changed_nothing`, so the rule that took it was the one for any
  `review_unresolved` task: "its review still has findings".

## What we want

The flow:

1. A check ends. The code host says how: passed, failed or stopped, and why.
2. One function says whose failure it is and the next step.
3. Whoever owns that kind of failure takes it. Each owner exists today.
4. A fix round ends. It records its cause, and the Task Manager decides from the cause.
5. Every page says what happened, in the same words.

- **The code host says how a check ended.** `CheckRun` says it ended passed, failed (one of its own steps failed)
  or stopped (it did not finish: canceled, timed out, stale, never started). A stopped one carries the host's
  reason, and its time limit when the limit stopped it. The GitHub adapter reads these from the conclusion and
  the check's annotations. No file outside `code_hosts/` reads a conclusion: `PASSING_CONCLUSIONS` and
  `HEALTHY_CONCLUSIONS` go, and a test fails a file that reads one.
- **`failures.of_check` answers for a check that did not pass**, beside `of_run`, with the standard library only,
  so the workflow, the activities and the Task Manager all call it. Its caller gives it what is known: how the
  check ended, whether the base fails it too, whether GitHub Actions is down, how often it was started again at
  this commit, and how long it usually takes (`repo_health.py` keeps `usual_seconds`).

  | How the check ended | Whose | What happens |
  | --- | --- | --- |
  | Failed, and the base fails it too | The base's | The base's repair has it, as now |
  | Failed | Not known, then the work's | One re-run for the task, as now. Then a fix run, with the log |
  | Stopped while GitHub Actions is down | An outside system's | The task waits for Actions |
  | Stopped: canceled, a lost runner, stale, never started | Not known, then an outside system's | Started again. Stopped again: a person is asked, with the host's reason |
  | Stopped at its time limit, and it usually takes most of that limit | A setting's | Started again. Stopped again: the repo's limit is too low |
  | Stopped at its time limit, and it usually ends well inside it | The work's | Started again. Stopped again: a fix run, told the limit, the usual time and the step that was running |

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
  new version of each event, and a changed step of the run workflow goes behind `workflow.patched`.
- **The design doc gets the rule** under Friction rules: a model is sent only a failure that is the work's.

## Decisions

- **A failed check keeps its one re-run before a fix run.** A re-run costs minutes and no money. A model run for a
  failure by chance is the mistake this spec removes.
- **A stop at the time limit is not always the repo's.** A change can make a test hang. How long the check usually
  takes tells the two apart, and a fix run is sent only for a hang.
- **No new tool for the agent.** A fix run that finds nothing to change is read from its ending, and its answer is
  kept for the next model and for the person.
- **`review_unresolved` stays one status.** The cause beside it decides, so no table, event or page learns a new
  status.

Paths: src/meta_harness/supervisor, src/meta_harness/code_hosts, src/meta_harness/run_service,
src/meta_harness/planner, src/meta_harness/said.py, config/prompts, console/src/features/tasks, tests,
docs/technical-design.md

## Tests

- `of_check`: one test for each row of the table.
- The GitHub adapter reads a canceled check whose annotation names its time limit as stopped at that limit.
- December 14, as a workflow test: a check stops, is started again and fails for a reason, a fix run pushes, and
  the check stops again. It is started again, no fix run starts, and no status says a review has findings.
- A check stopped twice at a limit it usually nears: no fix run starts, and the need is listed once for the repo.
- A check stopped twice at a limit it usually ends well inside: the fix run's prompt names the limit, the usual
  time and the step that was running.
- A fix round asked only for checks that changes nothing: the checks start again, and the review runs when they
  pass.
- A source test fails a file outside `code_hosts/` that reads a check's conclusion.
- A source test fails a `_because` kind that is in neither `CAUSES` nor the list of endings that are not stops.
- The recorded histories replay, and a history of the new path is recorded.
