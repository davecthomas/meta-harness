"""Starts the RunTask workflow for a task from the task service.

The workflow id is the task id, and Temporal refuses a second workflow for it:
a task runs in one RunTask workflow, unless an operator sent it back to the
queue (retry, or a merge they asked for), which starts another once the
earlier one has ended. Admission (the meta-harness
scheduler) will call this; until then `mh run start` does.
"""

import asyncio
from datetime import timedelta

from temporalio.client import Client, WorkflowFailureError
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from meta_harness import clients, errors
from meta_harness.health import dispatch
from meta_harness.planner.client import GoalsClient
from meta_harness.run_service import sandbox
from meta_harness.run_service.shared import (
    TASK_QUEUE,
    TEMPORAL_ADDRESS,
    TEMPORAL_NAMESPACE,
    RunTaskInput,
    RunTaskResult,
)
from meta_harness.run_service.workflows import RunTask

# The longest one RunTask workflow lives: longer than any wait inside it. A workflow holds for budget for
# up to a day and waits on an operator's review with no limit of its own, so a six-hour limit, as this was,
# ended those workflows mid-wait with the task still running and no one to answer. Temporal ends a workflow
# at its limit without running any of its code, so nothing a workflow does can be allowed to outlast it. A
# workflow that dies some other way is the supervisor's to notice, not this limit's.
EXECUTION_TIMEOUT = timedelta(hours=72)


class AlreadyStarted(errors.NotNow, RuntimeError):
    def __init__(self, task_id: str) -> None:
        super().__init__(f"task {task_id} already has a RunTask workflow")


class Unconfirmed(errors.OutsideError):
    """A repair may already be running. Keep its reservations until Temporal answers."""


async def client() -> Client:
    return await Client.connect(TEMPORAL_ADDRESS, namespace=TEMPORAL_NAMESPACE)


async def start(task_id: str, again: bool = False) -> str:
    """Starts the task's RunTask workflow and returns its workflow id.

    again: the task was sent back to the queue by an operator, so its earlier workflow has ended and a new one
    with the same id may follow it. Never two at once: one that is still running is refused either way.
    """
    state = await asyncio.to_thread(dispatch.legacy_start, task_id)
    if state == "running":
        raise AlreadyStarted(task_id)
    if state == "check":
        task = await asyncio.to_thread(clients.tasks().get, task_id)
        result = await asyncio.to_thread(clients.planner().health_start, task, "direct")
        if result["state"] != "ordinary":
            raise errors.NotNow(result["reason"])
    return await _start(await client(), task_id, again)


async def repair(task: dict, planner: GoalsClient, claim: str) -> None:
    """Consume one claim immediately before dispatch. Never turn an ambiguous acknowledgement into a retry."""
    temporal = await client()
    result = await asyncio.to_thread(planner.health_start, task, "consume", claim)
    if result["state"] != "sending" or result["workflow_id"] != task["id"]:
        raise errors.NotNow(result.get("reason", dispatch.CHANGED))
    try:
        await _start(temporal, task["id"], task["retries"] > 0, task["retries"])
        await asyncio.to_thread(planner.health_outcome, claim, True)
    except Exception as err:  # noqa: BLE001 - even a duplicate may be an earlier workflow for this task
        raise Unconfirmed(dispatch.PENDING) from err


async def accepted(workflow_id: str, attempt: int) -> bool:
    """A closed workflow with this attempt's memo counts too. An earlier attempt never counts."""
    temporal = await client()
    try:
        description = await temporal.get_workflow_handle(workflow_id).describe()
    except RPCError as err:
        if err.status == RPCStatusCode.NOT_FOUND:
            return False
        raise
    previous = (await description.memo()).get("health_attempt")
    if previous == attempt:
        return True
    if description.close_time and (previous is None or previous < attempt):
        return False
    raise Unconfirmed(dispatch.PENDING)


async def _start(temporal: Client, task_id: str, again: bool, attempt: int | None = None) -> str:
    memo = {"ref": task_id, "workspace": str(sandbox.task_dir_for(task_id))}
    reuse = WorkflowIDReusePolicy.ALLOW_DUPLICATE if again else WorkflowIDReusePolicy.REJECT_DUPLICATE
    try:
        handle = await temporal.start_workflow(
            RunTask.run,
            RunTaskInput(task_id=task_id),
            id=task_id,
            task_queue=TASK_QUEUE,
            execution_timeout=EXECUTION_TIMEOUT,
            id_reuse_policy=reuse,
            id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
            memo=memo if attempt is None else {**memo, "health_attempt": attempt},
        )
    except WorkflowAlreadyStartedError as err:
        raise AlreadyStarted(task_id) from err
    return handle.id


async def wait(task_id: str) -> tuple[RunTaskResult | None, str]:
    """Waits for the task's RunTask workflow to end. Returns its result, or None and why it did not complete."""
    handle = (await client()).get_workflow_handle_for(RunTask.run, task_id)
    try:
        return await handle.result(), "completed"
    except WorkflowFailureError as err:
        return None, str(err.cause or err)
