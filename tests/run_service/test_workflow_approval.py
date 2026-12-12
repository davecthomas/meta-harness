"""A task whose push changes a workflow file waits for a person, at every level, then pushes (RunTask._push)."""

import asyncio

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowFailureError
from temporalio.worker import Worker

from meta_harness.run_service.budget_activities import BudgetHold
from meta_harness.run_service.shared import AttemptRecord, OperatorMessage, RunTaskInput, TaskStatusRequest
from meta_harness.run_service.workflows import RunTask

from . import waits
from .test_replay import _task_activities, stored_attempt
from .test_review_loop import CHANGES, CLEAN, QUEUE, Script, env  # noqa: F401 - env is a fixture


class Task:
    """A task's run, with each time it waited, each status it was given, and each run it saved."""

    def __init__(self, env, script: Script):  # noqa: F811
        self.env, self.script = env, script
        self.holds: list[BudgetHold] = []
        self.statuses: list[TaskStatusRequest] = []
        self.saved: list[AttemptRecord] = []
        self.held = asyncio.Event()

    async def run(self, act=None):
        @activity.defn(name="budget_hold")
        async def budget_hold(hold: BudgetHold) -> None:
            self.holds.append(hold)
            if hold.waiting:
                self.held.set()

        @activity.defn(name="set_task_status")
        async def set_task_status(request: TaskStatusRequest) -> str:
            self.statuses.append(request)
            return request.status

        @activity.defn(name="record_attempt")
        async def record_attempt(record: AttemptRecord) -> None:
            stored_attempt(record)
            self.saved.append(record)

        mine = [budget_hold, set_task_status, record_attempt]
        names = {_Definition.from_callable(a).name for a in mine}
        made = [*self.script.activities(), *_task_activities(True, "g-1")]
        activities = [*[a for a in made if _Definition.from_callable(a).name not in names], *mine]
        async with Worker(self.env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities):
            handle = await self.env.client.start_workflow(
                RunTask.run, RunTaskInput(task="", repo="", task_id="t-1"), id=f"approve-{id(self)}", task_queue=QUEUE
            )
            if act:
                await act(handle)
            return await handle.result()


def _word() -> OperatorMessage:
    return OperatorMessage(message_id=1, text="any", when="workflow")


async def test_a_goal_that_merges_by_itself_waits_too_and_pushes_once_the_change_is_approved(env):  # noqa: F811
    script = Script(verdicts=[CLEAN], auto_merge=True, approvals=["d1"])
    task = Task(env, script)

    async def approve(handle):
        await asyncio.wait_for(task.held.wait(), timeout=30)
        assert len(script.publish_requests) == 1 and script.publishes == 0 and script.runs[1:] == []
        await handle.signal(RunTask.operator_message, _word())

    result = await task.run(approve)

    assert result.outcome == "merged" and script.publishes == 1
    assert len(script.runs) == 2, "the run is not paid for again: one run and one review"
    waited = [(h.waiting, h.on) for h in task.holds]
    assert waited == [(True, "workflow_change"), (False, "workflow_change")]
    assert ".github/workflows/ci.yml" in task.holds[0].reason


async def test_a_word_for_another_change_only_asks_again(env):  # noqa: F811
    """The push itself reads the approval: what the workflow is told pushes nothing."""
    script = Script(verdicts=[CLEAN], auto_merge=True, approvals=["d1", "d1", "d1"])
    task = Task(env, script)

    async def words(handle):
        for asked in (1, 2, 3):
            await waits.until(
                lambda asked=asked: len(script.publish_requests) >= asked and len(task.holds) >= asked,
                f"approval asked for {asked} times",
            )
            assert script.publishes == 0
            await handle.signal(RunTask.operator_message, _word())

    result = await asyncio.wait_for(task.run(words), timeout=60)
    assert result.outcome == "merged" and script.publishes == 1 and len(script.publish_requests) == 4


async def test_a_fix_run_that_changes_a_workflow_file_waits_again(env):  # noqa: F811
    script = Script(verdicts=[CHANGES, CLEAN], auto_merge=True, fix_commits=["c1"], approvals=["", "d2"])
    task = Task(env, script)

    async def approve(handle):
        await asyncio.wait_for(task.held.wait(), timeout=30)
        assert script.publishes == 1, "the first push is out, and the fix waits"
        await handle.signal(RunTask.operator_message, _word())

    result = await task.run(approve)
    assert result.outcome == "merged" and script.publishes == 2


async def test_with_no_approval_in_a_day_the_task_ends_and_nothing_was_pushed(env):  # noqa: F811
    script = Script(verdicts=[CLEAN], auto_merge=True, approvals=["d1"])
    task = Task(env, script)

    with pytest.raises(WorkflowFailureError):
        await task.run()

    assert script.publishes == 0 and task.statuses[-1].status == "failed"
    assert "nobody approved its change to .github/workflows/ci.yml within a day" in task.statuses[-1].reason
