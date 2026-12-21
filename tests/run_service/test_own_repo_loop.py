"""The task's workflow on Muxxy's own repo: once a review passed a change, it asks the gate whether the change waits for a
person (change_gate.approval_due), and what each answer does. The gate itself is tested in test_change_gate.py."""

import uuid

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.worker import Worker

from meta_harness.run_service.shared import ApprovalDue, ApprovalRequest, MergeResult, RunTaskInput, TaskStatusRequest
from meta_harness.run_service.workflows import RunTask
from meta_harness.supervisor import failures

from .test_replay import _task_activities
from .test_review_loop import CHANGES, CLEAN, QUEUE, Script, env  # noqa: F401

WAITS = ApprovalDue("waits", "sysadmin", "new_dev", "held for approval: a sysadmin approves it")
TASK = "t-own"


async def _ran(env, script: Script, goal_id: str = "g-1") -> list[TaskStatusRequest]:  # noqa: F811
    """Runs a task of the Task API's to its end. Returns each status it was given, the last one last."""
    given: list[TaskStatusRequest] = []

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        given.append(request)
        return request.status

    theirs = [a for a in _task_activities(True, goal_id) if _Definition.must_from_callable(a).name != "set_task_status"]
    async with Worker(
        env.client, task_queue=QUEUE, workflows=[RunTask], activities=[*script.activities(), *theirs, set_task_status]
    ):
        await env.client.execute_workflow(
            RunTask.run,
            RunTaskInput(task="", repo="", task_id=TASK),
            id=f"run-task-{uuid.uuid4().hex[:8]}",
            task_queue=QUEUE,
        )
    return given


async def test_a_change_that_waits_ends_ready_for_its_approver_and_no_merge_is_asked_for(env):  # noqa: F811
    """At YOLO too, where the goal would merge it."""
    script = Script(verdicts=[CLEAN], auto_merge=True, own_repo=True, dues=[WAITS])
    ended = (await _ran(env, script))[-1]
    assert script.dues_asked == [ApprovalRequest(TASK, "https://github.com/owner/repo/pull/7")]
    assert script.merge_requests == [] and script.goals_asked == []
    assert (ended.status, ended.reason_kind) == ("ready", failures.HELD_KINDS[failures.HELD_APPROVAL])
    assert (ended.reason_facts["needs"], ended.reason_facts["why"]) == ("sysadmin", "new_dev")


async def test_it_asks_only_once_the_review_passed(env):  # noqa: F811
    script = Script(verdicts=[CHANGES, CLEAN], fix_commits=["c1"], own_repo=True, dues=[WAITS])
    await _ran(env, script)
    assert len(script.dues_asked) == 1 and [p.round_no for p in script.posted] == [1, 2]
    unresolved = Script(verdicts=[], auto_merge=True, own_repo=True, dues=[WAITS])
    await _ran(env, unresolved)
    assert unresolved.dues_asked == [] and unresolved.merge_requests == []


async def test_an_approved_change_merges_whatever_its_goals_level_and_the_merge_is_no_operators_word(env):  # noqa: F811
    script = Script(verdicts=[CLEAN], auto_merge=False, own_repo=True, dues=[ApprovalDue("approved", "sysadmin")])
    ended = (await _ran(env, script))[-1]
    assert ended.status == "closed" and script.goals_asked == []
    assert [request.by_operator for request in script.merge_requests] == [False]


@pytest.mark.parametrize("own_repo", [True, False])
async def test_any_other_change_follows_its_goal_and_another_repo_asks_no_gate(env, own_repo):  # noqa: F811
    script = Script(verdicts=[CLEAN], auto_merge=False, own_repo=own_repo)
    await _ran(env, script)
    assert script.goals_asked == ["g-1"] and script.merge_requests == []
    assert bool(script.dues_asked) is own_repo


async def test_a_merge_the_gate_holds_ends_the_task_as_the_wait_does(env):  # noqa: F811
    """The merge asks the gate itself: what it answers there says who the change waits for, as the wait's does."""
    held = MergeResult(
        state="blocked", head_sha="c0", detail="held for approval", held=failures.HELD_APPROVAL,
        approval={"needs": "trusted", "why": "not_trusted"},
    )  # fmt: skip
    script = Script(verdicts=[CLEAN], auto_merge=True, own_repo=True, merges=[held])
    ended = (await _ran(env, script))[-1]
    assert (ended.status, ended.reason_kind) == ("ready", "held_for_approval")
    assert (ended.reason_facts["needs"], ended.reason_facts["why"]) == ("trusted", "not_trusted")


async def test_a_held_review_asks_the_yolo_on_this_task_too(env):  # noqa: F811
    script = Script(
        verdicts=[CHANGES, CLEAN], fix_commits=["c1"], hold_minutes=30, nobody=True, own_repo=True,
        dues=[ApprovalDue("approved", "sysadmin")],
    )  # fmt: skip
    await _ran(env, script)
    assert script.nobody_asked[0] == ("g-1", TASK)
