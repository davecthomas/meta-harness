# Rules for every build of VL-16183 (read all of this before you design anything)

You are building one pull request in the repo at your working directory (Muxxy's control plane, `meta-harness`). Work only in your own worktree. Commit locally when done. Do NOT push and do NOT open a pull request: the reviewer does both.

## What this is part of

Jira issue VL-16183: "Checks and fix rounds: each check runs once, and each failure goes to its owner". The spec is not on main. Read it first, all of it:

    git show origin/VL-16183-whose-failure:docs/specs/whose-failure.md

Earlier parts are merged. Read their code before you design: `git log origin/main --oneline -12` shows them (subjects start `fix/check-endings:`, `fix/check-owners:` and so on). What they built, in short:

- `code_hosts.CheckRun` says how a check ended: `ended` is PASSED, FAILED or STOPPED, with `stop`, `reason`, `limit_seconds`, `skipped`, `neutral`. The names live once in `src/meta_harness/check_endings.py`. No file outside `code_hosts/` reads a conclusion.
- `supervisor/failures.py`: `of_check` says whose a check that did not pass is and the next step; `of_checks` orders several checks' answers into one state and cause; `check_stop(task)` gives the cause when a task's review loop ended on a stopped check; `CAUSES` holds each recorded cause.
- `run_service/checks_again.py`: the one ledger read (`earlier`), the one ledger record (`record`) and the one loop that runs a workflow run's jobs again (`run_again`).
- `code_hosts.usual_seconds`: each check's usual time, from a run that passed.
- A record holds data and `said.py` derives the words (`_Facts`, `CHECK_WORDS`).
- `run_service/checks_again.py` also holds the one restart (`restart`, a close and reopen of the pull request), the one rule for "restarted at this head" (`restarted_at`), and the one question about the base's workflow files (`workflows_behind`). The GitHub adapter leaves out the check runs a newer workflow run took the place of (`GitHub._standing`).
- `planner/check_limits.py`: a check's time limit that is too low is the repo's, listed once per repo, raised by one task; the waiting tasks are held by the planner and sent back by the Task Manager (`rules._limit_low`). `planner/goal_issue.py` files an issue under a goal.
- Every kind a run ends with is in exactly one of three places in `supervisor/failures.py`: a row of `CAUSES`, `RECORDS_CAUSE` (a stop whose real cause differs by record, recorded as its `cause` fact: `RunTask._stopped_by` gives a run's end, `failures.wrapped_cause` an inner loop's, `failures.reviewer_cause` a review run's, which records none for an end that speaks of the task's own work, `WORK_ENDS`) or `NOT_STOPS`. `failures.NO_GRANT` is the spend cause a run with no grant records. `tests/supervisor/test_every_ending.py` reads the workflow's source and fails a kind in none of the places or in two; `tests/run_service/test_stop_causes.py` holds what each stop records. A new kind you add goes in one of the three.
- A task whose review loop stopped is decided and worded from its cause. `failures.review_stop(task)` says why it stopped, `failures.findings_left(cause)` whether a review's findings still stand (`failures.FINDINGS`, a fix run's own end in `WORK_ENDS`, or no known cause), `failures.left_findings(task)` the same for a task, and `failures.review_passed(task)` whether the Task Manager found its review passed at the pull request's current commit (from its standing, `standing.review_passed`). `rules._parked` decides in this order: a cause a person lifts (`PERSON_LIFTS`: an ask, never a run), an outside system's or a reviewer's own cause (`REVIEWER_STOPS`: back to review with the retry waits, then an ask), a stopped check, a passed review (main's clean rule, with no Task Manager step for a person's cause), findings standing (fix rounds on a stronger model, a start over, a person), anything else (`_stopped_review`, situation `review_ended_by_cause`). `rules._ask_after_stop` and `moves.after_stop` are the one ask and the one ranking for a failed task and a stopped review. `Facts.cause` and `Facts.cause_facts` hold the cause once. The needs list (`planner/actions.py`), the tracker line and the Board read the same functions. Every new cause needs a row in `TABLE` of `tests/supervisor/test_stopped_review_by_cause.py`.

## Other agents work in this repo

Other agents open pull requests here at the same time. Fetch and start from the newest `origin/main` at the moment you begin. Work only in your own worktree and on your own branch. Do not touch, clean up, rebase or delete any other branch, worktree or pull request, and do not use `git stash`. Change a file your brief does not need only when the task cannot be done without it, and name it in your report.

## The owner's standing rule for this work

One definition per decision, one function per mechanism, data recorded and words derived where they are read. Before you write a function, search for the one that already does it and extend it. If you find the same decision written in more than one place, make it one function and say so in your report. Do not copy a loop, a ledger write, a predicate or a sentence. Follow existing code only where it is sound; fix a weak pattern your change builds on when the fix is small, and name it in your report when it is large. Think of every place the same class of thing shows up, not only the one named in your brief: search for each name, label and field you change and update each copy.

## Rules from AGENTS.md that bite here (read the file too)

- A merge deploys itself, and old and new code run side by side for a few seconds. A migration only adds. An event type's schema never changes once merged: register a new version beside it (`tests/events/registered_schemas.json`), and declare every field the writer sends. A prompt's values never change once merged: new text with other values is a new prompt file beside the old (`tests/prompt_values.json`). A change to which activities, timers, signals or child workflows a workflow runs, or their order, goes behind `workflow.patched`; `tests/run_service/test_replay.py` replays recorded histories; record a history of any new path (its docstring says how) and keep the old ones.
- A warning or error log message that main already has keeps its words (System health knows a problem by them). Only a message you add may be new.
- Every string for people (a `said.py` sentence, an error and its remedy, a need's sentence, an issue template, console text) goes through the speak-simply and no-ai-slop2 skills in `config/skills/` before it is committed: short plain sentences, no em-dashes, no "not X but Y". Every error says what to do next. US English. The product is "Muxxy".
- A call to the code host goes through `code_hosts.of(work)`; a new read is a method on the `CodeHost` interface and its GitHub adapter. No test calls GitHub, a model provider or Google Cloud.
- What needs the operator is decided in `planner/needs.py` through `planner/actions.py`; no page or prompt works it out.
- Type hints on every parameter and return value. Docstrings say what and why. A new feature is new files; touch a central file only to register.
- A pull request sets no version: leave `VERSION`, `pyproject.toml`, `src/meta_harness/__init__.py`, `console/package.json` and lock-file version lines alone.
- `docs/technical-design.md` stays true to the code: update every place that describes what you change. Present tense, what the code does, no build status, nothing about later pull requests.
- A branch that answers for a state it does not know must not answer "passed" or "healthy" by falling through: name the states it handles and raise for the rest.

- `fix/fix-changed-nothing` (PR #1694; in your base only if `git log origin/main --oneline -5` shows its subject) adds: the cause `checks_still_fail` (`failures.CHECKS_STILL_FAIL`, `KEEPS_WORK`: nothing starts it over), the review loop's once-more run of failed checks after a fix round that changed nothing (`ChecksRequest.again`, patch `fix-changed-nothing-checks-again`), `pull_request_summary` version 2 (`changed`), the `asked` fact on `fix_changed_nothing`, and `moves.holds` counting a lifting move's tries. A person's ask never starts with Open, Read, Look or Check (`tests/test_principles.py` P6), and a low-detail sentence is at most two sentences: put where something is in a kind's `more`.

## Checks to run before you commit, and report each result line exactly

- The tests of what you changed while you work.
- `uv run ruff check .` and `uv run ruff format --check src tests`.
- Types as CI does (the job "type errors this change adds" in `.github/workflows/control-plane.yml`): add a worktree of `origin/main` in a temp folder, run `uvx pyright@1.1.407 <that folder>/src --pythonpath .venv/bin/python --outputjson > base.json || true` and `uvx pyright@1.1.407 src --pythonpath .venv/bin/python --outputjson > head.json || true`, then `python3 deploy/type_ratchet.py base.json head.json --strip <that folder>/`. It must say "0 added". Remove the temp worktree after.
- `uv run pytest -q tests/run_service/test_replay.py`.
- The whole suite once at the end: `uv run pytest -q -n auto`. Tests marked `db` need Postgres at `MH_DATABASE_URL`; start the local one the way `tests/conftest.py` or the Makefile says. If the database cannot be reached, stop running tests and say so.
- Your checkout's test databases keep the event schemas of an earlier run. If the whole suite fails only with "event type ... changed its schema" for a version you added in this build, the stale row is in your local test database, not in the code: CI starts from empty databases. Say so in your report.
- If you change the console: in `console/`, `npm ci`, `npm test`, `npm run build`.

## Commit

One commit with the subject your brief gives. End the message with a `Co-Authored-By:` line that names the model you run on, as your own session's attribution note gives it, then this line:

    Claude-Session: https://claude.ai/code/session_019prY9veN9oL5zM1epXjzR9

## Report back

What you changed, file by file in one line each; each decision in your brief and how the code meets it; anything you could not do and exactly why; every check you ran with its exact result line; any place you found the same thing written twice (fixed or not); console strings now false or missing (when you did not change the console); anything in the spec that this pull request touches and leaves undone.
