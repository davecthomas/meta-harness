# A task that keeps failing the same way moves to a stronger model, or stops

## Why

Some tasks go round the same step many times. Their checks fail, a fix run changes the code, and the checks fail
again. Each round costs a fix run, a wait for the checks and often another review.

Production's records for December 1 to 30 show where this happens. They cover 563 coding tasks, 1,960 runs and $740.

- **Most tasks never go round.** 333 tasks (59%) needed no fix run. 138 needed one, and 47 needed two.
- **A few go round many times.** 45 tasks (8%) needed three or more fix runs. They took $156, which is 21% of the
  spend. A task with no fix run merged in a median 0.4 hours. A task with five or more took 6.2 hours.
- **Failed checks start most rounds.** Of 402 fix runs, failed checks started 47%. A review that asked for changes
  started 35%.
- **One fix run usually ends it.** Checks failed on a pull request 197 times. After 144 of them (73%), one fix run
  changed the code and the checks passed. After 29 (14%), the fix run changed the code and the same check failed
  again.
- **Chance is common.** Muxxy ran failed checks again with no change 246 times. They passed 83 times (34%).
- **Reviews rarely go round.** 114 tasks had one review that asked for changes, and 12 had two or more. Of 162
  findings judged after a fix run, 3 were not fixed.
- **One run rarely repeats itself.** 19 long coding runs did not finish. In those runs, the median count of a call
  repeated with the same answer was 0. Twelve of them ran out of turns while still making progress.

So the repeated work is across a task's rounds. The last words of the 169 fix runs in those 45
tasks show three ways a task goes round:

- **Rounds undo each other.** One round removes a line and a later round puts it back. In one task a fix run
  restored an entry of a guard test's list (`tests/planner/test_needs.py`) that an earlier round had removed. In
  another, one round removed assertions from `tests/test_deploy.py` and a later round restored one.
  `src/meta_harness/run_service/earlier_rounds.py` records the same thing from December 5.
- **The same failure comes back.** The fix run changes the code, and the same test fails again.
- **The failure is not the change's.** The test fails on the base too, a test timed out, or the log was cut before
  the test's name. The fix run then changes nothing, or changes code that did not need it.

A fourth pattern looks like a loop and is none. A fix run runs only a few tests. The checks then fail
on another test of the same check. The check's name repeats, but the failure moved.

Two gaps keep Muxxy from ending these rounds early:

- **Muxxy records the failed check and leaves out the failed tests.** A `pull_request_checks` event lists check names.
  Only a re-run's ledger row keeps what a check's log said failed (`CodeHost.failure_marks`). Of the 93 such rows of
  those 45 tasks, 5 hold any. So Muxxy cannot tell the same test failing again from a new test failing.
- **The stronger model is usually the same model.** When fix rounds do not settle a task, the Task Manager sends it
  back for fix rounds on a stronger model (`fix_again`). A fix run followed 19 times. In 17 of them it ran on the
  model that wrote the work. Either the tier above starts with that model, or the task's ceiling kept the task at its
  tier. That ceiling is the default tier a small or medium issue gets (`_ceiling` in
  `src/meta_harness/run_service/task_activities.py`).

## What we want

A stronger model is worth its cost for one kind of loop: the failure is the change's own, and a model tried to fix
it and missed. The records can say both. The base passes the check, so the failure is the change's. The fix run
changed the code, so the model tried. The same test fails, so it missed. No model's prose decides any of this.

- **Each failed round says which tests failed.** A new version of the `pull_request_checks` event holds, for each
  failed check, what its log said failed (`CodeHost.failure_marks`). A re-run's ledger row keeps the same under
  `failures` (`src/meta_harness/run_service/checks_again.py`).
- **One function says a task is stuck.** `stuck` in `src/meta_harness/run_service/earlier_rounds.py` takes a task's
  rounds as plain values. It gives one of three signs, or none:

  | Sign | What the records show |
  | --- | --- |
  | Same failure | After a fix run that changed the code, a check names a failed test that the round before named. For a review, a finding judged `not_fixed` (`finding_resolved`). |
  | Undone | A fix run's commit puts back a line that an earlier fix run of this pull request removed. Or it removes a line that an earlier one added. |
  | Nothing changed | The fix run left the branch where it was (`fix_changed_nothing`, as now). |

  A round gives no sign when the check fails on other tests than before, or when neither round's log names a test.
  The round limit (`review.max_rounds`) ends those, as now.
- **A stuck task's next fix run goes to the next model up, at once.** Today a stronger model comes only through
  `fix_again`, after `review.max_rounds` fix runs. With the sign Same failure or Undone, the review loop of
  `RunTask` (`src/meta_harness/run_service/workflows.py`) routes the next fix run itself, as `_fix_author` does after
  `fix_again`. It records the route with the method `stuck`. The change sits behind `workflow.patched`.
- **The fix run is told the sign first.** For Same failure, it gets the test that failed again and what the earlier
  fix run changed. For Undone, it gets the lines that went back and forth and what asked for each. This is a new fix
  prompt beside `fix-v5`, since it takes a new value.
- **The next model up is another model.** One function in `src/meta_harness/run_service/routing.py` picks it. It is
  the first pair of the tier above whose model has made no coding or fix run for this task. At the top tier, it is
  that tier's next such pair. `_fix_author` asks it where it now takes the tier's first pair.
- **A default ceiling does not hold a stuck task.** A ceiling that is only the default for the issue's size does not
  keep a stuck task at its tier. The turn checkpoint already reads it this way (`own_ceiling`). A person's `max_tier`
  still holds.
- **A sign on the next model up ends the rounds.** The task stops as `review_unresolved`, and its cause names the
  sign. Each new cause is a row of `CAUSES` in `src/meta_harness/supervisor/failures.py`, with its one sentence in
  `said.py`. The Task Manager offers no further `fix_again` for it (`fix_again_left`). Its other steps stay.
- **A failure outside the change never reaches a stronger model for a second try.** These rules stay as they are,
  and the table names every case:

  | What the round shows | Whose failure | What Muxxy does |
  | --- | --- | --- |
  | The check fails on the base's newest commit too | The base's | Waits for the base, as now |
  | The fix run changed nothing | Not known yet | Runs the checks once more, then gives the fix rounds to the next model up, as now |
  | A fix run ended blocked | Outside the code | Stops with the run's words, as now |
  | The fix run changed the code, and the same test fails | The change's | Gives the next fix run to the next model up |
  | A fix run undid an earlier round | The change's: two asks conflict | Gives the next fix run to the next model up, with both asks |
  | Either of the last two, on the next model up | No model on hand fixes it | Stops, with the sign as its cause |
  | No model is left above | The same | Stops, with the sign as its cause |

Paths: src/meta_harness/run_service/earlier_rounds.py, src/meta_harness/run_service/workflows.py,
src/meta_harness/run_service/routing.py, src/meta_harness/run_service/activities.py, src/meta_harness/events,
src/meta_harness/supervisor, src/meta_harness/said.py, src/meta_harness/code_hosts, src/meta_harness/prompts,
tests/run_service, tests/supervisor, tests/events, docs/technical-design.md

## Parts

Three pull requests, in this order:

1. **Record the failed tests, and say when a task is stuck.** The new `pull_request_checks` version and `stuck`.
   Nothing acts on a sign yet.
2. **The next model up.** The routing function, `_fix_author`'s use of it, and the default ceiling.
3. **The review loop acts on a sign.** The route with the method `stuck`, the new fix prompt, the new causes and
   their sentences, and `fix_again_left`.

## Tests

- A failed round's event names the failed tests of each failed check. A check whose log names none has an empty
  list.
- `stuck` gives Same failure when a fix run changed the code and a failed test of the round before fails again.
- It gives none when the same check fails on other tests, and none when neither round names a test.
- It gives Same failure for a finding judged `not_fixed`.
- It gives Undone when a fix run restores a line an earlier fix run removed, and when it removes a line an earlier
  one added. A line that the base brought in gives none.
- It gives Nothing changed for a fix run that left the branch where it was.
- With a sign after the first fix run, the second fix run is on another model, and the route's method is `stuck`.
- The next model up skips a pair whose model already ran for the task. It gives none when no other model is left.
- A task whose ceiling is the default for its size goes above it when stuck. A task with a `max_tier` stays under
  it.
- A sign on the next model up stops the task with that sign's cause. The Task Manager offers it no `fix_again`.
- A check that also fails on the base's newest commit starts no fix run on any model.
- `tests/supervisor/test_one_wording.py` holds each new cause to one sentence.
- The old histories still replay (`tests/run_service/test_replay.py`). Record a history of the new path.

## What the records cannot say yet

- **How often the same test failed again.** The 29 rounds above repeat a check's name. Some of them are a new test
  in the same check, and no record tells them apart.
- **How often a stronger model ends a loop.** It was rarely tried. Two models made most fix runs. After a fix run
  on the weaker one, the checks failed again 29 times of 164. After one on the stronger, 2 times of 18.

Part 1's event and part 3's route method answer both from the same records, a month after they ship.

## Out of scope

- **A check for repeated calls inside one run.** The records show almost none.
- **The turn checkpoint (`step_up_turns`).** A long run is no loop. The checkpoint has handed over no run. Three
  runs reached it, each on a model that also leads the tier above, and a handover to the same model only loses
  the run's context.
- **A new failed test after each fix.** The failure moved, so the task is not stuck.
- **Remembering, across tasks, a check that no code change passes.** Four tasks of one repository each failed the
  same check of the pull request's title. In each, one short fix run after `fix_again` said so and stopped.
- **Rules for `AGENTS.md` learned from loops, and a page that lists them.**
