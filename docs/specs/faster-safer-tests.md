# Faster, safer tests

## Why

The Python suite has 6,210 test functions, which pytest reports as 10,025 tests. Three things about it cost more than
its size:

- **Five safeguards have no test.** A bug was put in 420 lines picked at random, one at a time, and 60 got past the
  tests. Five of those would do real harm, and the whole suite passes with all five in place.
- **CI waits on work the tests repeat.** The slowest of the three test parts takes 6.7 to 9.7 minutes. The slowest 1%
  of the test functions take 28% of the test time.
- **Tests grow faster than the code.** From November 15 to December 22, 2026, test functions grew about 10 times and
  production lines about 6 times. No rule asks an author to reuse a test.

About 260 test functions are true repeats, an estimate from reading 50 of 1,289 candidates. Removing them saves about
4% of the test time, so it comes after the rest.

## Goals

| Measure | Goal |
|---|---|
| Serious safeguards with no test | None |
| Slowest CI test part | Under 7 minutes on every run |
| Bugs caught today that get through after a removal | None |
| Tests known to fail for the wrong reason | None |

The number of tests is not a goal. No part of this work removes a test to lower the count.

## The work

Each part below is one pull request, except part 6, which is one for each folder. Build them in this order: 3, 4, 1,
8, 5, 2, 7, 6. Parts 3 and 4 go first because they take the most time off a run. Parts 1 to 5 do not depend on each
other. Part 6 needs part 2.

### 1. Test the five safeguards

The code is right today. Add one test for each row. Put the bug in by hand, see the new test fail, and take it out
again. The pull request's description says this was done for each.

| Code | The bug to try | What the test checks |
|---|---|---|
| `planner/service.py`, the call to `pull_request_goal.refuse_merge_on_own` where a goal is created | Delete the call | `POST /v1/goals` for a pull request on Muxxy's own repo, with no stop given, is refused with the rule's message and saves no goal. Stopping at `build` is accepted |
| `run_service/activities.py`, `_committers` | `while start > 0` becomes `while start <= 0` | With a `step_up` run and then a `finished` run in `run_service.run`, both models are returned, so neither reviews its own work |
| `run_service/activities.py`, `merge_pr` | `state == "merged" and request.task_id` becomes `or` | A merge the code host refuses emits no `pull_request_merged` event |
| `acting.py`, `of_goal` | `< HELD_SECONDS` becomes `>= HELD_SECONDS` | A second read within 30 seconds gives the held connection. A read after that gives the goal's new one |
| `user_keys.py`, `backend` | `kind in ("gcp", "file") and where.strip()` becomes `or` | `vault:x`, `gcp:` and `file:` each raise `RuntimeError` |

The first test goes in `tests/planner/test_pull_request_goal.py`, which has the test of the rule itself, and the third
in `tests/run_service/test_merge.py`. Each of the others goes beside the tests of the same module.

Paths: tests

### 2. Add the rule on reusing tests

Add this to `AGENTS.md`, as a section named Tests after Build and test:

```text
- Before you add a test, search for one that already checks the behavior. Add to it when the setup, the action and
  the expected behavior are the same. A new row in a table-driven test is the cheapest way.
- Write a separate test for a different behavior, failure, connection between two parts, or past bug.
- A rule needs two tests: one for the rule, and one that fails when the code stops applying it.
- Do not join unrelated checks in one test to keep the count down.
- When you remove a test, name the test that still checks its behavior.
```

Add this to the Tests section of `config/skills/pull-request-review/SKILL.md`, after its first line:

```text
- A new test that repeats what another test checks is a finding. Name the other test. It is a follow-up and does not
  block. A test that checks that a rule is applied does not repeat the test of the rule.
```

Paths: AGENTS.md, config/skills/pull-request-review

### 3. Walk the Task Manager's facts once

Four tests each walk every combination of facts in `tests/supervisor/test_rules.py` `_every`. Together they take 189
seconds of processor time. In a trial, one walk that makes the same checks passed and took 66.

- Keep `test_every_combination_of_facts_has_an_owner_a_driver_and_for_a_person_a_button`, one run for each goal state.
- Move into it the checks of two tests in `tests/supervisor/test_moves.py`, then delete those two. Each check stays a
  helper with its own name and message, as `_owned_rightly` is now.
  - `test_every_move_offered_is_a_known_one_and_only_an_operator_is_offered_any`
  - `test_the_standings_step_owner_is_the_owner_of_every_situation_the_rules_return`. It checks each pair of owner and
    situation once, so keep its `seen` set.
- Delete `test_every_remedy_the_rules_can_name_has_a_module` in `tests/supervisor/test_remedies.py`. `_owned_rightly`
  checks that every action is in `ACTIONS`, and `test_the_rules_actions_and_the_registry_agree` checks that `ACTIONS`
  and the registry match. Between them they check the same thing.

`tests/test_principles.py` has a different walk, `_walk`, which takes about 45 seconds. It is cached in each worker,
so with four workers it runs four times. The whole file takes 322 seconds of processor time.

- Raise `pytest-xdist` to 3.9.0 in `pyproject.toml` and run `uv lock`. With pytest 9.2.0, version 3.8.0 ignores the
  group mark and gives no error. PR #1897 makes the same upgrade, so skip this step if it has merged.
- Mark the tests that call `_walk` or `_walked` with `pytest.mark.xdist_group("principles-walk")`. Mark the two that
  reach the walk through `CHANNELS` as well, and no others:
  - `test_every_channel_serves_text_and_none_breaks_the_rule`
  - `test_a_text_that_no_longer_breaks_the_rule_leaves_the_list`
- Add `--dist loadgroup` to pytest's `addopts` in `pyproject.toml`, so every parallel run keeps the group on one
  worker. A run without `-n` must still work.
- Do not join this walk to the first one. They vary different facts.

In a trial with four workers on a busy Mac, the file fell from 507 to 135 seconds of processor time. Without the two
channel tests in the group it took 502, since every worker still walked. The group has not been timed in CI. If the
part does not get faster there, leave the group out and say so in the pull request.

Paths: tests/supervisor, tests/test_principles.py, pyproject.toml, uv.lock

### 4. Make the planner tests' setup cheaper

**Reuse FastAPI's field checkers.** FastAPI builds a checker for every field of every route each time a test makes an
app. In a trial on 1,187 planner tests, reusing them passed every test. Setup fell from 438 to 203 seconds, and
processor time from 377 to 251. In a second trial, on 228 of them, every reused checker matched a new one. Add this to
`tests/conftest.py`, and call it once when the file loads:

```python
def _reuse_field_checkers() -> None:
    """Gives a field the checker the first app made for it, since building them is most of an app's setup."""
    try:
        from fastapi._compat import v2

        build = v2.TypeAdapter
    except (ImportError, AttributeError):
        return  # FastAPI moved its private part: the tests run as before, only slower.
    made: dict = {}

    def reuse(annotated, *, config=None):
        kind, *rest = get_args(annotated)
        key = (kind, repr(rest), repr(config))
        try:
            found = made.get(key)
        except TypeError:
            return build(annotated, config=config)
        if found is None:
            # The type is kept too, so no later one can take its address and its repr.
            found = made[key] = (build(annotated, config=config), annotated)
        return found[0]

    v2.TypeAdapter = reuse
```

Add type hints as `AGENTS.md` asks. This is test code only. Nothing in `src` changes.

**Start `tests/planner/test_goal_sort.py` with no goals.** Its tests page through every goal other tests left behind.
The file takes 81 seconds in a full run and 14.6 on an empty database. Add a fixture that runs
`TRUNCATE planner.goal CASCADE` on `db.connect`, as `tests/planner/test_woken_goals.py` does. Have the file's `goals`
fixture ask for it before `world`. Each worker has its own database, so this is safe.

Before merging, run the planner tests three ways: in parallel, in random order, and each file alone. All must pass.
Fix a file that fails alone, since it relies on another file's setup. The random order needs a plugin; run it with
`uv run --with pytest-randomly` and do not add it to the project.

Paths: tests/conftest.py, tests/planner

### 5. Fix the talk lines that go missing

In 400 CI runs, seven Python test jobs failed and then passed on the same commit. Two tests in
`tests/planner/test_talk_lines.py` caused four of them, with the last line of a conversation missing:

- `test_a_command_with_words_or_an_amount_writes_a_line_that_holds_neither`
- `test_a_kept_line_holds_none_of_a_commands_words_or_its_amount`

The likely cause is in Muxxy. `_answered` in `planner/talk.py` shows the person the line, answers the model, and only
then keeps the line. When the person ends the conversation, `_run` stops every command still under way, so a line
the person saw may never be kept. A trial made this happen. With `talk_lines.keep` held for 0.3 seconds before its
write started, the person saw three lines and none was kept. With each line kept before it was shown, all three were.

1. Add the failing test first. Replace `talk_lines.keep` with one that waits before it writes, end the conversation,
   and find the line missing. Holding `_write` back does not show the bug: it runs in a thread, and a write that has
   started finishes.
2. Keep each line before showing it, in `_answered` and in `_from_model` where a reply has no tool call. A write that
   fails still shows the line, as `test_a_line_that_cannot_be_kept_leaves_the_conversation_running` checks.
3. Correct the two places that say a line is kept after it is shown: the docstring of `_answered`, and What Muxxy
   understood in `docs/technical-design.md`.

Part 3 should fix two more of the seven, which were Task Manager walks that reached their time limit. The last one
seems to be `test_every_channel_serves_text_and_none_breaks_the_rule` in `tests/test_principles.py`. Its cause is not
known, so do not change it until it fails again.

Paths: src/meta_harness/planner/talk.py, tests/planner/test_talk_lines.py, docs/technical-design.md

### 6. Remove repeats, one folder at a time

`faster-safer-tests/candidates.csv` lists the 1,289 test functions to read. They are candidates only because other
tests run the same lines. About four in five check something of their own and stay.
`faster-safer-tests/sample-reads.csv` has the 50 already read, with a verdict and a reason for each. Skip a listed test
that has since been renamed or removed.

A test goes only when both of these hold:

1. **Someone reads it** and names the kept test that checks the same result.
2. **The removal check passes.** It breaks each line the test runs, one at a time. If only the test being removed
   notices a break, the test stays.

The first pull request of this part adds the removal check to the repo as `scripts/check_removal.py`, with a test. The
working version is `faster-safer-tests/check_removal.py`. It reads two files that the new script must make for
itself, from one run with `--cov-context=test` and `--junitxml`:

- `ctx.json`: for each file under `src/meta_harness`, each line and the test functions that run it. Leave out lines
  that run at import.
- `times.json`: each test function's seconds.

The check edits source files and puts each back, so it runs only in a copy of the repo. It skips lines that more than
150 test functions run. For a test that runs only such lines it proves nothing. The description says so for each such
test, and the read alone decides.

| Order | Folder | Candidates |
|---|---|---|
| 1 | `tests/planner` | 541 |
| 2 | `tests/run_service` | 263 |
| 3 | `tests/supervisor` | 139 |
| 4 | Files directly in `tests` | 114 |
| 5 | The other nine folders | 232 |

Stop in a folder when 50 reads in a row find fewer than five repeats. A folder waits while an open pull request
changes its tests. Each description has a table of the tests removed, the kept test for each, and the check's result.

These stay, whatever the check says:

- Tests that read source, workflow or config files. Line overlap cannot judge them.
- Tests of access, money, data loss or recovery.
- Rows of a table-driven test. Each can be run by name, and most cost almost nothing.
- The workflow replay tests.

Paths: tests, scripts

### 7. Move the history recorders out of the suite

Eleven test functions record workflow histories, and all are skipped on every run. Move them from
`test_replay.py`, `test_resume.py`, `test_retry_keeps_work.py` and `test_fix_again_stronger.py` to
`tests/run_service/record_histories.py`. pytest does not collect that name by itself, so they run only when named:
`uv run pytest -q tests/run_service/record_histories.py`. Remove their skip conditions, and the exception for these
skips in `.github/workflows/control-plane.yml`, so any skipped test fails the job. Update the docstring of
`test_replay.py`. No recorded history changes.

Keep `MH_RECORD_HISTORIES`. Fifteen places in nine files read it inside tests that run every time, and write a history
that has no file yet when it is set. `test_replay.py` has two of them.

Paths: tests/run_service, .github/workflows/control-plane.yml

### 8. Test the twelve connections nothing checks

In each of these, one part stops telling another and no test notices. Add a test that fails without the connection, and
check it as in part 1.

| Code | What is lost without it |
|---|---|
| `run_service/checks_again.py` `restart`, `if workflows` | The record of which workflows were started again |
| `tasks/service.py` `drive`, `emit_status` | Other services hear of the Task Manager's move |
| `trackers/github.py` `rewrite`, `self.mark` | Muxxy's label on a rewritten issue |
| `tasks/approvals.py` `send_back`, `_show` | Which files and commit the approver saw |
| `planner/close_removed.py` `_closed`, `link_changes.record` | The event for a closed issue |
| `planner/service.py` `reopen`, `plan_asked` | The plan of a reopened goal that needs one |
| `planner/service.py` `reopen`, `sweep_one` | The sweep of a reopened goal at once |
| `planner/issue_builder.py` `_split`, the last `kept.keep` | A finished split, so a retry pays for the model again |
| `tasks/run_times.py`, `seen.for_user` in the cache key | Separate answers for each person who asks |
| `planner/splits.py` `DRAFT_SCHEMA`, the `needs` field | The answer that says which part needs which (PR #1357) |
| `health/store.py`, `windows` where one problem is judged again | The comparison with deploys |
| `run_service/activities.py`, `_poll_pause` in the waits for checks | The wait ends when its worker stops |

Paths: tests

## Done when

- Each of the five bugs in part 1, put back alone, fails a test. So does each connection in part 8.
- The slowest CI test part takes under 7 minutes on ten runs in a row, pull requests and main both counted. If it does
  not after parts 3 and 4, say which tests take the time now. Do not add more CI parts.
- No removed test was the only one to notice a break.
- `AGENTS.md` and the review skill hold the rule.

## Not in this work

- A target for the number of tests.
- Turning table-driven tests into subtests or loops to lower the count.
- The console's tests.
- Tests for the 37 other missed bugs in ordinary behavior. Whoever next changes that code adds them.
- A monthly report or a new CI check on test growth.

## Where the numbers come from

Commit `c48de7a0`, December 22, 2026, except these from December 23: the times in part 3, on `ec437d45` with four or
five workers on a 10-core Mac, and the CI times, from the first five runs after PR #1998. One reader judged the 50
candidates and the missed bugs. On December 23 the bugs in parts 1 and 8 were put back in, and the tests nearest the
code all passed. Nobody has checked the calls on the 50. The full evaluation is at
https://claude.ai/artifact/QgTy49r3Py8gXYzDynCL3S.
