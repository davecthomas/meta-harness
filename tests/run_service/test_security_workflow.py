"""At Assertive and YOLO another model's security review stands where a person's approval did: before the push
of a workflow change (RunTask._push) and before the merge of a pull request that changes what runs with the
control plane's own access (RunTask._merge). It is a capped review run on the default branch."""

import asyncio

import pytest
from temporalio.client import WorkflowFailureError

from meta_harness.run_service.shared import OperatorMessage, SecurityResult
from meta_harness.run_service.workflows import RunTask

from .test_review_loop import BRANCH, CLEAN, REVIEWER_A, REVIEWER_B, Script, env  # noqa: F401 - env is a fixture
from .test_workflow_approval import Task

FOUND = [{"path": ".github/workflows/ci.yml", "body": "It prints a secret."}]
PASS = [{"verdict": "clean", "summary": "It adds a retry.", "findings": []}]
FAIL = [{"verdict": "changes", "summary": "It leaks a secret.", "findings": FOUND}]
NO_VERDICT = [None]


async def _run(task, act=None):
    return await asyncio.wait_for(task.run(act), timeout=60)


async def _approve(task, handle):
    await asyncio.wait_for(task.held.wait(), timeout=30)
    await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="any", when="workflow"))


async def test_a_workflow_change_the_review_passes_is_pushed_with_nobody_asked(env):  # noqa: F811
    script = Script(verdicts=[CLEAN], auto_merge=True, approvals=["d1"], security=[PASS])
    task = Task(env, script)

    result = await _run(task)

    assert result.outcome == "merged" and script.publishes == 1 and len(script.publish_requests) == 2
    assert task.holds == [], "no person was asked"
    asked, kept = script.security_asked[0], script.security_kept[0]
    assert (asked.subject, asked.pr_url, asked.goal_id) == ("d1", "", "g-1")
    assert (kept.subject, kept.reviewer, kept.review) == ("s-d1", REVIEWER_A.label, PASS[0])
    assert any("checking its change to .github/workflows/ci.yml for security" in s.reason for s in task.statuses)


async def test_the_review_is_a_run_under_the_tasks_spend_limit_on_the_default_branch(env):  # noqa: F811
    """Not a call beside the task: the grant caps it, its cost counts, and the branch it judges cannot steer it."""
    script = Script(verdicts=[CLEAN], auto_merge=True, approvals=["d1"], security=[PASS])

    result = await _run(Task(env, script))

    run = next(r for r in script.runs if r.prompt == "security")
    assert run.branch == "" and run.from_run == "", "never the author's branch or commit"
    assert 0 < float(run.spend_limit_usd) < float(script.runs[0].spend_limit_usd), "what the task has left"
    assert [a.tier for a in result.attempts] == ["standard", "review", "review"]
    assert float(result.spent_usd) == 3.0, "each run's cost is the task's"


async def test_a_security_review_before_the_push_is_saved_as_no_review_of_the_pull_request(env):  # noqa: F811
    """It runs at the review tier but is no review round. The pull request's own review still takes round 1, and
    a resumed task counts only the runs saved with pr_review (the pr-review-rounds patch)."""
    script = Script(verdicts=[CLEAN], auto_merge=True, approvals=["d1"], security=[PASS])
    task = Task(env, script)

    result = await _run(task)

    saved = [s.attempt for s in task.saved]
    assert saved == result.attempts, "each run is saved as the workflow holds it"
    assert saved[1].run_id == next(r.run_id for r in script.runs if r.prompt == "security")
    assert [(a.tier, a.pr_review) for a in saved] == [("standard", True), ("review", False), ("review", True)]
    assert [p.round_no for p in script.posted] == [1], "the security review takes no round number"


async def test_a_security_review_before_a_merge_is_saved_as_no_review_of_the_pull_request(env):  # noqa: F811
    script = Script(verdicts=[CLEAN, CLEAN], auto_merge=True, fix_commits=["c1"], security=[FAIL, PASS])
    task = Task(env, script)

    result = await _run(task)

    saved = [s.attempt for s in task.saved]
    security = {r.run_id for r in script.runs if r.prompt == "security"}
    assert saved == result.attempts and len(security) == 2
    assert [a.pr_review for a in saved if a.run_id in security] == [False, False]
    assert [a.pr_review for a in saved if a.run_id not in security] == [True, True, True, True]


async def test_a_change_the_review_fails_goes_to_a_fix_run_from_the_unpushed_commit(env):  # noqa: F811
    script = Script(verdicts=[CLEAN], auto_merge=True, approvals=["d1", "d2"], security=[FAIL, PASS])
    task = Task(env, script)

    result = await _run(task)

    assert result.outcome == "merged" and script.publishes == 1 and task.holds == []
    assert [a.tier for a in result.attempts] == ["standard", "review", "fix", "review", "review"]
    first, fix = script.runs[0], script.runs[2]
    assert (fix.from_run, fix.branch) == (first.run_id, ""), "it goes on from the commit that was not pushed"
    asked = next(p for p in script.prompts if p.kind == "fix")
    assert asked.findings == FOUND and "nothing was pushed" in asked.summary and "git diff HEAD" in asked.summary
    assert (asked.branch, asked.base) == (BRANCH, "main")
    assert [r.run_id for r in script.publish_requests] == [first.run_id, fix.run_id, fix.run_id]
    assert [a.subject for a in script.security_asked[:2]] == ["d1", "d2"], "the fixed change is reviewed afresh"


@pytest.mark.parametrize(
    ("security", "approvals", "rounds", "said"),
    [
        ([FAIL, FAIL], ["d1", "d2"], 1, "a security review did not pass it: It leaks a secret."),
        ([FAIL], ["d1"], 0, "a security review did not pass it: It leaks a secret."),
        ([NO_VERDICT], ["d1"], 3, f"{REVIEWER_B.label} gave no verdict"),
        ([SecurityResult(asked=True, why="it is too long")], ["d1"], 3, "gave no verdict: it is too long"),
    ],
    ids=["fixes used up", "no fixes", "no verdict", "cannot be read"],
)
async def test_what_is_not_passed_ends_the_task_at_once_and_waits_for_nobody(
    env,  # noqa: F811
    security,
    approvals,
    rounds,
    said,
):
    script = Script(auto_merge=True, approvals=approvals, security=security, max_rounds=rounds)
    task = Task(env, script)

    with pytest.raises(WorkflowFailureError):
        await _run(task)

    assert script.publishes == 0 and task.holds == []
    assert len([r for r in script.runs if r.from_run]) == (1 if rounds == 1 else 0)
    last = task.statuses[-1]
    assert last.status == "failed" and said in last.reason and "Nothing was pushed" in last.reason


async def test_a_pass_the_push_still_refuses_is_a_persons_and_is_not_reviewed_again(env):  # noqa: F811
    """The push reads the verdict itself, and the level may have changed since. The task then asks a person."""
    script = Script(verdicts=[CLEAN], auto_merge=True, approvals=["d1", "d1"], security=[PASS])
    task = Task(env, script)

    result = await _run(task, lambda handle: _approve(task, handle))

    assert result.outcome == "merged" and [a.subject for a in script.security_asked if not a.pr_url] == ["d1"]
    assert task.holds[0].waiting


async def test_a_level_that_asks_a_person_still_does(env):  # noqa: F811
    script = Script(verdicts=[CLEAN], auto_merge=True, approvals=["d1"])
    task = Task(env, script)

    result = await _run(task, lambda handle: _approve(task, handle))

    assert result.outcome == "merged" and [r for r in script.runs if r.prompt == "security"] == []
    assert task.holds[0].reason.endswith("nothing is pushed until you approve that change")


async def test_a_merge_is_reviewed_at_its_commit_first(env):  # noqa: F811
    script = Script(verdicts=[CLEAN], auto_merge=True, security=[PASS])

    result = await _run(Task(env, script))

    asked, merge = script.security_asked[0], script.merge_requests[0]
    assert result.outcome == "merged" and (asked.head_sha, asked.subject) == ("c0", "")
    assert asked.pr_url.endswith("/pull/7") and script.security_kept[0].subject == "s-c0"
    assert (merge.goal_id, merge.by_operator) == ("g-1", False), "so the merge can read the verdict itself"


async def test_a_merge_the_review_fails_goes_to_a_fix_run_and_the_new_commit_is_reviewed(env):  # noqa: F811
    script = Script(verdicts=[CLEAN, CLEAN], auto_merge=True, fix_commits=["c1"], security=[FAIL, PASS])

    result = await _run(Task(env, script))

    assert result.outcome == "merged"
    assert [a.tier for a in result.attempts] == ["standard", "review", "review", "fix", "review", "review"]
    assert [m.head_sha for m in script.merge_requests] == ["c1"], "nothing merged at the commit that failed"
    asked = next(p for p in script.prompts if p.kind == "fix")
    assert asked.findings == FOUND and "it was not merged" in asked.summary
    assert [a.head_sha for a in script.security_asked] == ["c0", "c1"]


async def test_a_merge_out_of_fix_rounds_says_the_security_review_stopped_it(env):  # noqa: F811
    script = Script(verdicts=[CLEAN], auto_merge=True, max_rounds=0, security=[FAIL])

    result = await _run(Task(env, script))

    assert result.outcome == "review_unresolved" and script.merge_requests == []
    assert "A security review did not pass pull request #7: It leaks a secret. No fix" in result.outcome_reason
    assert "No fix round was left" in result.outcome_reason


async def test_a_merge_with_no_verdict_merges_nothing_and_is_the_task_managers(env):  # noqa: F811
    """It once went on to the merge, which held it for a person."""
    script = Script(verdicts=[CLEAN], auto_merge=True, security=[NO_VERDICT])
    task = Task(env, script)

    result = await _run(task)

    assert result.outcome == "review_unresolved" and script.merge_requests == [] and script.security_kept == []
    assert "gave no verdict, so it did not merge" in result.outcome_reason and task.holds == []
    assert REVIEWER_B.label not in result.outcome_reason, "no model in what a person reads"
    assert [r.candidate.label for r in script.runs if r.prompt == "security"] == [REVIEWER_A.label, REVIEWER_B.label]


async def test_a_second_refusal_of_a_workflow_change_is_a_persons_to_approve(env):  # noqa: F811
    """The task has one fix run for a refused change. Sent back with more, one task was refused through 13 runs."""
    script = Script(verdicts=[CLEAN], auto_merge=True, approvals=["d1", "d2"], security=[FAIL, FAIL], security_fixes=1)
    task = Task(env, script)

    result = await _run(task, lambda handle: _approve(task, handle))

    assert result.outcome == "merged" and len([r for r in script.runs if r.from_run]) == 1, "one fix run"
    asked = task.holds[0]
    assert asked.waiting and asked.on == "workflow_change"
    assert "a security review did not pass its change" in asked.reason and "It leaks a secret" in asked.reason
    assert asked.reason.endswith("Nothing is pushed until you approve that change")


async def test_a_second_refusal_of_a_merge_is_a_persons_and_nothing_sends_it_back(env):  # noqa: F811
    script = Script(
        verdicts=[CLEAN, CLEAN], auto_merge=True, fix_commits=["c1"], security=[FAIL, FAIL], security_fixes=1
    )
    task = Task(env, script)

    result = await _run(task)

    assert result.outcome == "clean" and script.merge_requests == [], "nothing merged"
    assert len([p for p in script.prompts if p.kind == "fix"]) == 1, "one fix run"
    assert "A security review did not pass pull request #7, after the one fix run" in result.outcome_reason
    last = task.statuses[-1]
    assert last.reason_kind == "security_refused" and last.reason_facts["found"] == "It leaks a secret"


async def test_a_merges_own_fix_that_left_a_refusal_standing_says_which_review_asked(env):  # noqa: F811
    """What stopped it is the fix that changed nothing. That it was a security review's is what keeps it unmerged."""
    script = Script(
        verdicts=[CLEAN, CLEAN],
        auto_merge=True,
        merge_checks=["failed"],
        fix_commits=["c1", "c1"],
        security=[PASS, FAIL],
    )
    task = Task(env, script)

    await _run(task)

    ended = task.statuses[-1]
    assert (ended.status, ended.reason_kind) == ("review_unresolved", "merge_fix_unresolved")
    assert (ended.reason_facts["cause"], ended.reason_facts["asked"]) == ("fix_changed_nothing", "security")
