"""Records the workflow histories that test_replay.py replays against the current code (its docstring says why).

pytest collects only `test_*.py` files by itself, so these recorders run only when this file is named. After a workflow
change behind its patch, add a scenario or a recorder here and run:

    uv run pytest -q tests/run_service/record_histories.py

It records each history that has no file yet. A recorded file is never rewritten: it is a workflow a deploy would find
running.
"""

import asyncio
from datetime import timedelta

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.worker import Worker

from meta_harness.run_service.base_checks import FailedBaseCheck
from meta_harness.run_service.budget_activities import BudgetHold
from meta_harness.run_service.resume_activities import ResumeState
from meta_harness.run_service.shared import (
    ApprovalDue,
    ChecksResult,
    MergeResult,
    OperatorMessage,
    RunTaskInput,
)
from meta_harness.run_service.workflows import RunTask
from meta_harness.supervisor import failures

from .test_fix_again_stronger import _router, _state
from .test_replay import HISTORIES, _public, _task_activities
from .test_resume import EARLIER, NOTHING, _earlier_with, _open, _passed, _resume
from .test_retry_keeps_work import _failed_outside, _keeps
from .test_review_loop import CHANGES, CLEAN, LIMIT_LOW, NEEDS_FIRST, QUEUE, Script, env  # noqa: F401 - env is a fixture


def _only_once(name: str) -> None:
    """Skips a history that has its file already: an old history is what a deploy finds running, so it stays as it is."""
    if (HISTORIES / f"{name}.json").exists():
        pytest.skip(f"{name} is recorded already")


# What each recorded history ran: the review loop's verdicts and fix commits, and whether its goal merges.
# Every one is a Task API task, as every deployed RunTask is: it loads the task, moves its status, and records.
SCENARIOS = {
    "clean-review-merged": {"verdicts": [CLEAN], "goal_id": "g-1", "auto_merge": True},
    "changes-fix-clean-waiting": {"verdicts": [CHANGES, CLEAN], "fix_commits": ["c1"], "goal_id": "g-1"},
    "no-verdict-unresolved": {"verdicts": []},
    # Recorded after the operator-messages patch, so the patched path replays too.
    "patched-operator-messages-merged": {"verdicts": [CLEAN], "goal_id": "g-1", "auto_merge": True},
    # Recorded after the merge-checks patch: a failed check on the merge commit, fixed by a new pull request.
    "patched-merge-checks-fixed": {
        "verdicts": [CLEAN, CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "merge_checks": ["failed", "passed"],
    },
    # After the run-prompt patch: each run's prompt recorded before it starts, the fix run's after the merge too.
    # Built from patched-merge-checks-fixed, the same scenario, with the patch marker and the record_prompt
    # activities the new code schedules put in place; it replays only against code with the patch.
    "patched-run-prompt-merge-checks-fixed": {
        "verdicts": [CLEAN, CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "merge_checks": ["failed", "passed"],
    },
    # After the same-diff-no-review patch: the base came in without changing the diff, so the new head's checks
    # ran and it merged on the clean review it had.
    "patched-same-diff-merged": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "merges": [("head_changed", "c9", "same"), "merged"],
    },
    # After the merge-checks-judged patch: the task says it waits on the merge commit's checks, and a check
    # that failed with no output starts no fix run.
    "patched-merge-checks-judged-silent": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "merge_checks": ["silent"],
    },
    # After the workflow-approval patch: the push waits for a person to approve its change to a workflow file.
    "patched-workflow-approval": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "approvals": ["d1"],
        "approve": True,
    },
    # After the no-review-hold patch: the policy's review wait is skipped where nobody is asked, and not where
    # a person is.
    "patched-no-review-hold": {
        "verdicts": [CHANGES, CLEAN],
        "fix_commits": ["c1"],
        "goal_id": "g-1",
        "auto_merge": True,
        "hold_minutes": 30,
        "nobody": True,
    },
    # After the loop-steps patch: the task says it waits for checks, reviews and fixes as each starts.
    "patched-loop-steps-fixed": {
        "verdicts": [CHANGES, CLEAN],
        "fix_commits": ["c1"],
        "goal_id": "g-1",
        "auto_merge": True,
    },
    "patched-review-hold-asks": {
        "verdicts": [CHANGES, CLEAN],
        "fix_commits": ["c1"],
        "goal_id": "g-1",
        "hold_minutes": 30,
    },
    # After the security-review patch: another model fails a workflow change, a fix run goes on from it, the
    # review passes the new one, and it is pushed and merged.
    "patched-security-review": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "approvals": ["d1", "d2"],
        "security": [
            [{"verdict": "changes", "summary": "It leaks.", "findings": [{"path": "ci.yml", "body": "A secret."}]}],
            [CLEAN],
        ],
    },
    # And before the merge of a pull request: failed, fixed, and passed at the new commit.
    "patched-security-review-merge": {
        "verdicts": [CLEAN, CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "fix_commits": ["c1"],
        "security": [
            [{"verdict": "changes", "summary": "It leaks.", "findings": [{"path": "deploy/a", "body": "A secret."}]}],
            [CLEAN],
        ],
    },
    # A refused change gets one fix run, counted on the task: a workflow change refused again waits for a
    # person's approval, and a pull request refused again is left for a person to merge.
    "security-one-fix": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "approvals": ["d1", "d2"],
        "approve": True,
        "security_fixes": 1,
        "security": [
            [{"verdict": "changes", "summary": "It leaks.", "findings": [{"path": "ci.yml", "body": "A secret."}]}],
            [{"verdict": "changes", "summary": "It leaks.", "findings": [{"path": "ci.yml", "body": "A secret."}]}],
        ],
    },
    "security-one-fix-merge": {
        "verdicts": [CLEAN, CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "fix_commits": ["c1"],
        "security_fixes": 1,
        "security": [
            [{"verdict": "changes", "summary": "It leaks.", "findings": [{"path": "deploy/a", "body": "A secret."}]}],
            [{"verdict": "changes", "summary": "It leaks.", "findings": [{"path": "deploy/a", "body": "A secret."}]}],
        ],
    },
    # After the base-repair patch: the merge waits through a rerun of the base's failed checks, then merges.
    "patched-base-repair": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "merge_wait_minutes": 30,
        "base": ["rerunning", "healthy"],
    },
    # After the budget-hold patch: each run of a goal's task first reads the goal's budget.
    "patched-budget-hold-merged": {"verdicts": [CLEAN], "goal_id": "g-1", "auto_merge": True},
    # After the plan-task patch: a goal's planning task ends closed after its run, with no publish and no review.
    "patched-plan-task": {"goal_id": "g-1", "task_type": "plan"},
    # After the review-hold patch: a review that asks for changes waits for an operator, then its fix run starts.
    "patched-review-hold": {"verdicts": [CHANGES, CLEAN], "fix_commits": ["c1"], "goal_id": "g-1", "hold_minutes": 5},
    # After the smoke-task patch: a deploy's smoke task ends closed after its run, as a planning task does.
    "patched-smoke-task": {"task_type": "smoke"},
    # After the operator-review patch: an operator took the review over, and their verdict decided the round.
    "patched-operator-review": {
        "verdicts": [CHANGES, CLEAN],
        "fix_commits": ["c1"],
        "goal_id": "g-1",
        "claim": "dave",
        "operator_verdict": '{"keep": [1], "findings": [{"path": "app.py", "line": 3, "body": "Also this."}]}',
    },
    # After the worker-restart patch: the worker stops under the first run, and the same run is taken up again.
    "patched-worker-restart": {"verdicts": [CLEAN], "goal_id": "g-1", "auto_merge": True, "worker_restarts": 1},
    # After the review-loop-worker-restart patch: the worker stops under the loop's wait for checks, and the loop
    # goes on where it was.
    "patched-review-loop-worker-restart": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "loop_restarts": 1,
    },
    # After the worker-stop-spends-no-try patch: the worker stops under prepare, which runs again once it is back.
    "patched-worker-stop-spends-no-try": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "prepare_restarts": 1,
    },
    # After the review-follow-ups patch: a second round's new finding on code the first passed is a follow-up,
    # and the pull request merges with no second fix run.
    "patched-review-follow-ups": {
        "verdicts": [CHANGES, CHANGES],
        "fix_commits": ["c1"],
        "goal_id": "g-1",
        "auto_merge": True,
        "follow_ups": [[0]],
    },
    # After the base-before-review patch: the base conflicts before the first review, a fix run resolves it,
    # and the review reads the resolved head.
    "patched-base-before-review": {
        "verdicts": [CLEAN],
        "fix_commits": ["c1"],
        "goal_id": "g-1",
        "auto_merge": True,
        "bases": ["conflict"],
    },
    # After the conflict-status patch: the task says it is resolving a conflict while that fix run runs, and
    # says when it is resolved.
    "patched-conflict-status": {
        "verdicts": [CLEAN],
        "fix_commits": ["c1"],
        "goal_id": "g-1",
        "auto_merge": True,
        "bases": ["conflict"],
    },
    # After the review-dismiss-by-id patch: a held round's second finding is a follow-up, and an operator
    # dismisses finding 3 as the page numbers it, which the hold matches by the finding's id.
    "patched-review-dismiss-by-id": {
        "verdicts": [
            {
                "verdict": "changes",
                "summary": "Three things.",
                "findings": [
                    {"path": "pyproject.toml", "line": 3, "body": "Revert the version bump."},
                    {"path": "README.md", "line": 1, "body": "A later tidy-up.", "blocking": False},
                    {"path": "app.py", "line": 9, "body": "Off by one."},
                ],
            },
            CLEAN,
        ],
        "fix_commits": ["c1"],
        "goal_id": "g-1",
        "hold_minutes": 5,
        "words": ["dismiss:1:3:The test covers it.", "proceed:1"],
    },
    # After the review-merge-bar patch: the reviewer marked its one finding as a follow-up, so it merges with
    # no fix run.
    "patched-review-merge-bar": {
        "verdicts": [
            {
                "verdict": "clean",
                "summary": "It does the task.",
                "findings": [{"path": "app.py", "line": 9, "body": "One more case.", "blocking": False}],
            }
        ],
        "goal_id": "g-1",
        "auto_merge": True,
    },
    # After the nothing-changed-check patch: the run changed nothing, another model found the work on the base
    # branch, and the task closed as already done.
    "patched-nothing-changed-already-done": {
        "run_changes_nothing": True,
        "verdicts": [{"verdict": "clean", "summary": "app.py already has the fix.", "findings": []}],
        "goal_id": "g-1",
    },
    # After the needs-a-person patch: the run changed nothing, and the check found that only a person can do the
    # work, so the task closed with the step.
    "patched-nothing-changed-needs-a-person": {
        "run_changes_nothing": True,
        "verdicts": [
            {
                "verdict": "changes",
                "summary": "Only a person can grant it.",
                "findings": [
                    {
                        "path": None,
                        "line": None,
                        "body": "Needs a person: grant the App a permission.",
                        "blocking": True,
                    }
                ],
            }
        ],
        "goal_id": "g-1",
    },
    # After the review-needs-work patch: the review says that another change must ship first, so the loop stops with
    # that cause and no fix run starts.
    "patched-review-needs-work": {"verdicts": [NEEDS_FIRST], "goal_id": "g-1", "auto_merge": True},
    # After the fix-needs-work patch: a fix run says the same with its needs_work tool, and nothing it did is pushed.
    "patched-fix-needs-work": {
        "verdicts": [CHANGES],
        "fix_needs_work": {"what": "the reader of the new format"},
        "goal_id": "g-1",
        "auto_merge": True,
    },
    # After the sandbox-blocked patch: the run ends `blocked` and changed nothing, so the task records its cause
    # and fails with no already-done check, no stronger model and no split.
    "patched-sandbox-blocked": {
        "run_blocked": {"what": "the sandbox refused api.example.com with a 403", "needs": "egress to api.example.com"},
        "run_changes_nothing": True,
        "goal_id": "g-1",
    },
    # After the base-checks patch: the run is told a check that fails on the base, the checks with no result
    # run beside it, and the review reads what they found.
    "patched-base-checks": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "base_missing": True,
        "base_checks": [
            FailedBaseCheck("uv run ruff check .", "E501 line too long"),
            FailedBaseCheck("uv run pytest -q", "found later"),
        ],
    },
    # After the canceled-run-cost patch: the task is canceled during its first run, and cleanup_run's cost for
    # it is recorded as its attempt before the task is marked canceled.
    "patched-canceled-run-cost": {"goal_id": "g-1", "cancel_runs": True, "cleanup_cost": "2.50"},
    # After the merge-base-health patch: the merge waits while the base's own checks run, then merges.
    "patched-merge-base-health": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "merge_wait_minutes": 30,
        "base": ["running", "healthy"],
    },
    # After the merge-off-hours-said patch: a System health fix that passes review outside off hours ends ready
    # and says when Muxxy merges it.
    "patched-merge-off-hours-said": {"verdicts": [CLEAN], "goal_id": "g-1", "merge_opens": "7 PM Chicago time"},
    # After the run-failure-owner patch: a failure on Muxxy's side (failures.of_run) takes the same run up again,
    # and it finishes and merges.
    "patched-run-failure-owner": {"verdicts": [CLEAN], "goal_id": "g-1", "auto_merge": True, "worker_restarts": 1},
    # And one that keeps failing: after the waits, the task fails outside it, with no other candidate tried.
    "patched-run-failure-owner-outside": {"verdicts": [CLEAN], "goal_id": "g-1", "worker_restarts": 50},
    # After the needs-work-cause patch: the run ends `needs_work`, so the task records its cause and fails with
    # nothing published and no other run.
    "patched-needs-work-cause": {
        "run_needs_work": {"what": "the tasks client that another task adds, which has not merged"},
        "goal_id": "g-1",
    },
    # After the cancel-meets-run-end patch: the run took the task's cancel and ended on its own failure on Muxxy's
    # side all the same. The run is stopped and counted, not taken up again, and the task ends canceled.
    "patched-cancel-meets-run-end": {
        "goal_id": "g-1",
        "cancel_runs": True,
        "cancel_ends_as": "HarnessUnavailable",
        "cleanup_cost": "2.50",
    },
    # After the run-stop-keeps-tries patch: a deploy stops the worker under the first run four times, more than
    # its three tries, and Temporal's next attempt of the same activity goes on each time. The task merges.
    "patched-run-stop-keeps-tries": {"verdicts": [CLEAN], "goal_id": "g-1", "auto_merge": True, "run_stops": 4},
    # After the base-checks-stop-keeps-tries patch: a deploy stops the base's checks once, and they run again.
    "patched-base-checks-stop-keeps-tries": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "base_missing": True,
        "base_checks": [FailedBaseCheck("uv run pytest -q", "found later")],
        "base_stops": 1,
    },
    # The head's only failed check fails on the base too: wait_checks says it passed with the base's failure
    # beside it, so no fix run starts, and the review and the merge follow. The workflow runs the steps it ran for
    # a pass before, so this needs no patch: it keeps the new path's answer under replay.
    "base-failures-reviewed": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "checks": {"c0": "inherited"},
    },
    # The same, with GitHub refusing the merge for that check: the task ends ready, waiting for the base.
    "base-failures-merge-waits": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "checks": {"c0": "inherited"},
        "merges": [
            MergeResult(state="blocked", head_sha="c0", detail="405: required check failed", checks="inherited")
        ],
    },
    # A check fails and gets its fix run, then stops at a time limit under twice its usual time at the fix's commit:
    # wait_checks says stopped, and the loop ends with no fix run and no review. The workflow acts only on an answer
    # the wait as it is now gives, so this needs no patch: it keeps the new path's answer under replay.
    "checks-stopped-limit-low": {
        "goal_id": "g-1",
        "checks": {"c0": "failed", "c1": LIMIT_LOW},
        "fix_commits": ["c1"],
    },
    # A newer commit holds the checks: nothing starts, and the loop goes on to review the pull request's new head.
    "checks-replaced-reviewed": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "checks": {"c0": ChecksResult(state="replaced", head="c5")},
    },
    # After the fix-changed-nothing-checks-again patch: a fix round asked only for a failed check changes nothing, so
    # the check runs once more at the same head. It fails the same way, and the loop ends on checks_still_fail.
    "patched-fix-changed-nothing-checks-fail": {
        "goal_id": "g-1",
        "checks": {"c0": "failed"},
        "checks_again": {"c0": "failed"},
        "fix_commits": ["c0"],
    },
    # The same, with the check passing once more: the review runs, and the task ends ready.
    "patched-fix-changed-nothing-checks-pass": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "checks": {"c0": "failed"},
        "checks_again": {"c0": "passed"},
        "fix_commits": ["c0"],
    },
    # After the own-repo-approval patch: the review passed a Muxxy dev's change to Muxxy's own repo, and it waits for
    # a person, whatever its goal says. No merge is asked for.
    "patched-own-repo-approval-waits": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "own_repo": True,
        "dues": [ApprovalDue("waits", "sysadmin", "new_dev", "held for approval")],
    },
    # The same, once a person approved it: it merges, and its goal is not asked.
    "patched-own-repo-approval-merged": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "own_repo": True,
        "dues": [ApprovalDue("approved", "sysadmin", "new_dev")],
    },
    # On Muxxy's own repo a change that waits for nobody follows its goal.
    "patched-own-repo-approval-not-needed": {
        "verdicts": [CLEAN],
        "goal_id": "g-1",
        "auto_merge": True,
        "own_repo": True,
    },
}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
async def test_record_a_history(env, name):  # noqa: F811 - env is the fixture imported above
    _only_once(name)
    scenario = dict(SCENARIOS[name])
    review = scenario.pop("review", True)
    goal_id = scenario.pop("goal_id", "")
    auto_merge = scenario.pop("auto_merge", False)
    task_type = scenario.pop("task_type", "")
    claim, operator_verdict = scenario.pop("claim", ""), scenario.pop("operator_verdict", "")
    # An operator's words to a held review, sent once the round waits for them.
    words = scenario.pop("words", [])
    # A person's approval of a workflow change, sent once the push waits for it.
    approve = scenario.pop("approve", False)
    script = Script(**scenario)
    script.auto_merge = auto_merge
    workflow_id = f"run-task-{name}"
    activities = [*script.activities(), *_task_activities(review, goal_id, task_type)]
    waiting = asyncio.Event()
    if claim or words or approve:
        # An operator's review: the claim arrives with the start, and the verdict once the round waits for it.
        # Or an operator's words to a review held for them.
        @activity.defn(name="budget_hold")
        async def budget_hold(hold: BudgetHold) -> None:
            if hold.waiting:
                waiting.set()

        activities = [a for a in activities if _Definition.from_callable(a).name != "budget_hold"] + [budget_hold]
    review_word = lambda n, text: OperatorMessage(message_id=n, text=text, when="review")  # noqa: E731
    # A run that waits to be canceled hears of it on a heartbeat, so heartbeats are sent at once.
    quick = {"max_heartbeat_throttle_interval": timedelta(milliseconds=50)} if script.cancel_runs else {}
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities, **quick):
        handle = await env.client.start_workflow(
            RunTask.run,
            RunTaskInput(task="", repo="", task_id=f"t-{name}"),
            id=workflow_id,
            task_queue=QUEUE,
            **(
                {"start_signal": "operator_message", "start_signal_args": [review_word(1, f"claim:{claim}")]}
                if claim
                else {}
            ),
        )
        if claim:
            await asyncio.wait_for(waiting.wait(), timeout=30)
            await handle.signal(RunTask.operator_message, review_word(2, f"verdict:{operator_verdict}"))
        if approve:
            await asyncio.wait_for(waiting.wait(), timeout=30)
            await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="d1", when="workflow"))
        if words:
            await asyncio.wait_for(waiting.wait(), timeout=30)
            for n, word in enumerate(words, 1):
                await handle.signal(RunTask.operator_message, review_word(n, word))
        if script.cancel_runs:
            await asyncio.wait_for(script.started.wait(), timeout=30)
            await handle.cancel()
        try:
            await handle.result()
        except Exception:  # noqa: BLE001 - a run that ends in failure is a history all the same
            pass
        history = await handle.fetch_history()
    HISTORIES.mkdir(exist_ok=True)
    (HISTORIES / f"{name}.json").write_text(_public(history.to_json()))


async def test_record_the_retried_routes_number_on_history(env):  # noqa: F811
    # After the retried-routes-number-on patch: a task retried with no pull request numbers its routes on.
    _only_once("patched-retried-routes-number-on")
    await _resume(
        env,
        Script(verdicts=[CLEAN]),
        "",
        ResumeState(attempts=list(EARLIER), route_no=2),
        record="patched-retried-routes-number-on",
    )


async def test_record_the_retried_runs_number_on_history(env):  # noqa: F811
    # After the retried-runs-number-on patch: a task retried with no pull request reads its earlier runs first.
    _only_once("patched-retried-runs-number-on")
    await _resume(
        env,
        Script(verdicts=[CLEAN]),
        "",
        ResumeState(attempts=list(EARLIER)),
        record="patched-retried-runs-number-on",
    )


async def test_record_the_clean_review_stands_history(env):  # noqa: F811
    # After the clean-review-stands patch: a retried task at the commit its last review passed merges unreviewed.
    _only_once("patched-clean-review-stands")
    await _resume(
        env, Script(auto_merge=True), "review", _passed("c5"), goal_id="g-1", record="patched-clean-review-stands"
    )


async def test_record_the_merge_asked_stands_history(env):  # noqa: F811
    # After the merge-asked-stands patch: a merge asked for on a goal with auto_merge off merges once the base is in.
    _only_once("patched-merge-asked-stands")
    script = Script(auto_merge=False, merges=[("head_changed", "c9", "same"), "merged"])
    await _resume(env, script, "merge", _open(), goal_id="g-1", record="patched-merge-asked-stands")


async def test_record_the_conflict_first_history(env):  # noqa: F811
    # After the conflict-first patch: a merge asked for that conflicts starts with the fix run that resolves it.
    _only_once("patched-conflict-first")
    script = Script(verdicts=[CLEAN], auto_merge=True, merges=["conflict", "merged"])
    await _resume(env, script, "merge", _open(), goal_id="g-1", record="patched-conflict-first")


async def test_record_the_resumed_rounds_history(env):  # noqa: F811
    # After the resumed-rounds patch: a resumed task's review rounds follow the ones it had.
    _only_once("patched-resumed-rounds")
    script = Script(verdicts=[CHANGES, CLEAN], fix_commits=["c6"])
    await _resume(env, script, "review", _open(), record="patched-resumed-rounds")


async def test_record_the_pr_review_rounds_history(env):  # noqa: F811
    # After the pr-review-rounds patch: a run that checks for done work or reviews security takes no round number.
    _only_once("patched-pr-review-rounds")
    script = Script(verdicts=[CLEAN])
    await _resume(env, script, "review", _earlier_with(NOTHING), record="patched-pr-review-rounds")


async def test_record_the_resume_standing_history(env):  # noqa: F811
    # After the resume-standing patch: a merge asked for whose base came in with the same diff merges unreviewed.
    _only_once("patched-resume-standing")
    script = Script(auto_merge=True, merges=[("head_changed", "c9", "same"), "merged"])
    await _resume(env, script, "merge", _open(), goal_id="g-1", record="patched-resume-standing")


async def test_record_the_retry_keeps_work_history(env):  # noqa: F811
    # After the retry-keeps-work patch: a task retried after a failure that was not the work's goes on from it.
    _only_once("patched-retry-keeps-work")
    keep, _ = _keeps(True)
    await _resume(
        env,
        Script(verdicts=[CLEAN]),
        failures.GOES_ON,
        _failed_outside(),
        record="patched-retry-keeps-work",
        extra=[keep],
    )


async def test_record_the_resumed_fixes_at_floor_history(env):  # noqa: F811
    # After the resumed-fixes-at-floor patch: a task sent back with its floor above its author's tier routes its fix
    # runs there, and a stronger pair fixes the review's findings.
    _only_once("patched-resumed-fixes-at-floor")
    _, route = _router()
    script = Script(verdicts=[CHANGES, CLEAN], fix_commits=["c6"])
    await _resume(
        env, script, "review", _state(), extra=[route], floor="complex", record="patched-resumed-fixes-at-floor"
    )
