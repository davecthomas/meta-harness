# Created by the meta-harness in run t-842622e721d5:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A long failure reason reaches the task whole: the run service cuts it only at the named cap (said.REASON_CAP)."""

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

from meta_harness import said
from meta_harness.run_service.shared import RunTaskInput, TaskStatusRequest
from meta_harness.run_service.workflows import RunTask

from .test_replay import _task_activities
from .test_review_loop import QUEUE, Script, env  # noqa: F401 - env is a fixture


async def test_a_3000_character_reason_reaches_the_task_in_said_raw_whole(env):  # noqa: F811
    reason = ("the sandbox stopped for a long and detailed reason. " * 70)[:3000]
    assert len(reason) == 3000
    seen: list[TaskStatusRequest] = []

    @activity.defn(name="prepare")
    async def prepare(request: RunTaskInput):
        raise ApplicationError(reason, type="Boom", non_retryable=True)

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        seen.append(request)
        return request.status

    base = [*Script().activities(), *_task_activities(False, "")]
    replaced = {"prepare", "set_task_status"}
    kept = [a for a in base if _Definition.from_callable(a).name not in replaced]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=[*kept, prepare, set_task_status]):
        with pytest.raises(WorkflowFailureError):
            await env.client.execute_workflow(
                RunTask.run,
                RunTaskInput(task="", repo="", task_id="t-whole"),
                id="run-task-t-whole",
                task_queue=QUEUE,
            )

    failed = [r for r in seen if r.status == "failed"]
    assert failed, [r.status for r in seen]
    served = said.served(failed[-1].reason, failed[-1].reason_kind, failed[-1].reason_facts)
    assert reason in served["raw"]
