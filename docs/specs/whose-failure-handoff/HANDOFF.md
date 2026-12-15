# VL-16183 handoff: where the build stands

Written 2026-12-15 at 7:05 AM Central, after PR #1694 merged. The CI section was added at 7:06 AM. Jira issue VL-16183: "Checks and fix rounds: each check runs once, and each failure goes to its owner".

## The spec

`docs/specs/whose-failure.md` on branch `VL-16183-whose-failure`, which is PR #1677. Read it with:

    git show origin/VL-16183-whose-failure:docs/specs/whose-failure.md

PR #1677 is never merged. Close it once the last part below has merged.

This folder (`docs/specs/whose-failure-handoff/` on the same branch) holds this doc and the plan files. Read them with `git show origin/VL-16183-whose-failure:docs/specs/whose-failure-handoff/<file>`, or check the branch out.

## The plan: 13 pull requests, merged one at a time

Each part is safe to deploy alone: a merge to main deploys itself.

| # | Part | PR or branch | State |
| --- | --- | --- | --- |
| 1 | The code host says how a check ended | PR #1678 | Merged, deployed |
| 2 | A stopped check is started again and goes to its owner | PR #1681 | Merged, deployed |
| 3 | Each check has one runner (prompts) | PR #1682 | Merged, deployed |
| 4 | The base's repair and the merge-commit wait share one question | PR #1686 | Merged, deployed |
| 5 | Every reader tells a stopped check from a failed one | PR #1689 | Merged, deployed |
| 6 | Starting checks again picks up changed workflow files | PR #1690 | Merged, deployed |
| 7 | A time limit that is too low is the repo's | PR #1691 | Merged, deployed |
| 8 | Every ending has a cause | PR #1692 | Merged, deployed |
| 9 | A stopped review is decided and worded from its cause | PR #1693 | Merged, deployed |
| 10 | A fix round that changes nothing starts the checks again | PR #1694 | Merged, deployed |
| 11 | `fix_again`'s fix runs use the stronger model it promises, and are told what earlier fix runs found | PR #1696 | Merged, deployed |
| 12 | The task's path and the console say what happened to a check | PR #1697 | Merged, deployed |
| 13 | Every page tells a stopped check from a failed one | PR #1699 | Merged, deployed. It took the sound parts of the draft on branch `VL-16183-pages-say-stopped` |
| 14 | A failed task is decided from its cause, and a cause a person or a wait lifts never gets a stronger model | PR #1698 | Merged, deployed |

Every part is built. The spec's "Status of the build" section says which pull request built each part of "What we want", where each of its tests is, and what is left for later. The design doc notes of parts 11 to 14 are applied in PR #1700. PR #1695 cut the wait for this repo's checks to about 6 minutes, which settles the CI section below.

Part 11 needs part 10's code. Parts 12 and 13 both change the console and `said.py`, so build them one at a time too.

## CI checks: why jobs have time limits, and why they take so long

**Why the limits exist.** GitHub lets a job run for up to 6 hours unless its workflow sets `timeout-minutes`. Every job in `.github/workflows/` sets one, so a stuck job (a hung test, a server that never answers) stops in minutes and frees the pull request, where it would otherwise hold it for 6 hours. The workflow comments say a limit "only stops a stuck job, so it sits well above" a normal run, and the coverage job's is "about one and a half times the slowest".

**What went wrong.** The coverage check, "what this change adds unchecked" in `control-plane.yml`, reruns the whole suite under coverage to report which changed lines no test ran. It decides nothing: it ignores its own test results (`|| true`) and is not a required check. It has outgrown its limit twice:

- Dec 10: at a 15-minute limit, GitHub cut it off on four pull requests, and each needed a rerun before it could merge. PR #1371 moved the type check into a job of its own and raised the limit to 25 minutes.
- Dec 15: PR #1694's first run was cut off at 25 minutes. The rerun passed in 19:39, with "4 failed, 7102 passed".

**Why it takes so long.** Four tests walk every combination of the Task Manager's facts and decide each one. Under coverage on CI, each passes its per-test limit (pytest-timeout: 120 s, or 360 s in `tests/test_principles.py`) and fails:

- `tests/test_principles.py::test_p1_every_situation_has_an_owner_and_a_next_step` (over 360 s)
- `tests/test_principles.py::test_every_channel_serves_text_and_none_breaks_the_rule[standing]` (over 360 s)
- `tests/supervisor/test_moves.py::test_every_move_offered_is_a_known_one_and_only_an_operator_is_offered_any` (over 120 s)
- `tests/supervisor/test_rules.py::test_every_combination_of_facts_has_an_owner_a_driver_and_for_a_person_a_button` (over 120 s)

Together they hold the runner's workers for up to 16 minutes before they are stopped. Measured on a 10-core Mac: the slowest walk takes 75 s plain and 156 s under coverage, and the whole suite about 3 minutes plain and 5:44 under coverage. CI's runner is about 3.4 times slower under coverage (19:39 against 5:44).

The walks grow with every cause, situation and fact the Task Manager learns, and VL-16183 added many. `_walk()` in `tests/test_principles.py` is cached, but only inside one test process. Under `pytest -n auto`, each worker that runs one of these tests walks again.

The same tests pass in the plain "control plane tests" job (7 minutes), where nothing slows them. The other long checks on PR #1694 took: zero-cost end-to-end 12:49, the console part of the sandbox check 9:09, console web app 7:04. So the coverage check decides how long each pull request waits: 13 to 20 minutes, plus a rerun when it is cut off.

**Is it a problem? Yes.**

- A cut-off costs a rerun of up to 25 minutes before a merge, though nothing is wrong with the change.
- The coverage report is incomplete: the four tests stop early, so lines that only they run are reported as untested.
- It gets worse with each change to the Task Manager. Raising the limit from 15 to 25 minutes on Dec 10 bought five days.

**What would fix it (not built), smallest first:**

1. Keep the four walks out of the coverage run, behind a mark the coverage job leaves out. They still run, and must pass, in "control plane tests".
2. Make the walks cheaper: share one walk among the tests that need it, or skip facts that cannot change the decision.
3. Then set the coverage job's limit back to about one and a half times its slowest normal run.

## What is in this folder

- `build-rules.md`: the rules every part was built under, and what the merged parts added. Read it before any brief.
- `pr7b-brief.md`, `pr9a-brief.md`, `pr9b-brief.md`: the design decisions for parts 11, 12 and 13, already settled. Each brief says what to read first and which tests to add.
- `scripts/verify-build.sh`: the checks run on each commit before its push. Run it from the worktree's root: lint, format, the type count against main, replay, the console's tests and build, then the whole suite.
- `scripts/walk.py`, `compare.py`, `asknew.py`: decide every task record shape at every autonomy level, on main and on a branch, and list what changed. Used to check that a Task Manager change asks a person only where it should.

## How each part went to main

1. Branch from a fresh `origin/main`, named `VL-16183-<name>`.
2. Build, commit, run `scripts/verify-build.sh` on the commit.
3. Push and open the pull request, titled `fix/<name>: ...` (the title becomes the merge commit's subject and sets the version bump).
4. Wait for every check. Before merging, confirm none failed and that main has not changed the branch's files since they ran.
5. Squash-merge with `--subject "<PR title> (#N)"`, then confirm the deploy run of that commit succeeds.

Other agents open pull requests in this repo. Before each push and merge, compare `gh pr list` against the branch's files.

## Found and not built

- The fix prompt (`config/prompts/fix-v5.txt`) never asks a fix run that changes nothing to say why. Since part 10, a person is told that answer is in the pull request's description. Part 11's brief covers this.
- Console texts that are false for the cause `checks_still_fail`: the Merge as it is confirm, `needCommands.ts` and the help on Start over. The task's page has no mark for a fix round that changed nothing. Part 12's brief covers these.
- `checks_still_fail` does not wait for the default branch to move. A person presses Retry.
- `rules._failed` still offers a stronger model for a failed task whose cause only a person can lift.
- The coverage check is near its time limit and four tests fail under it: see "CI checks" above.
- `tests/tasks/test_task_service.py` leaves a held task that later tests in the same database can read. PR #1693 only made the one test that read it stop depending on it.

## State of the machine

- The main folder `/Users/davidthomas/code/davecthomas/meta-harness` is on `main`.
- Part 13's work is in the worktree `.claude/worktrees/agent-aefc9153e22b2ea42`, on branch `VL-16183-pages-say-stopped`.
- Production is Google Cloud project `stagwell-machine-meta-harne`. Pass `--project` to every `gcloud` command.
