"""A task whose pull request merged or closed outside Muxxy: the Task Manager cancels its run with a reason that says
so, and the run stops, is counted, and ends the task as that end: closed as merged, or canceled as closed without
merging (supervisor/pulls.py). Any other cancel still ends the task canceled."""

import asyncio
import os
import uuid
from datetime import timedelta

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowFailureError, WorkflowHandle
from temporalio.worker import Worker

from meta_harness.run_service.shared import AttemptRecord, OperatorMessage, RunTaskInput, TaskStatusRequest
from meta_harness.run_service.workflows import RunTask
from meta_harness.supervisor import pulls

from .test_replay import HISTORIES, _public, _task_activities
from .test_review_loop import QUEUE, REPO, Script, env  # noqa: F401 - env is a fixture

PR_URL = f"https://github.com/{REPO}/pull/7"


async def _stopped(env, reason: str | None, paused: bool = False, workflow_id: str = ""):  # noqa: F811 - the fixture
    """Starts a task whose run goes on until it is canceled, or whose goal is paused before its run starts, and
    cancels it with `reason` (None: a cancel with none) as the run goes on or as the task waits for its goal.
    Returns the status writes, the attempts recorded, the runs started and the workflow's history."""
    script = Script(cancel_runs=True, cleanup_cost="2.50")
    statuses: list[TaskStatusRequest] = []
    recorded: list[AttemptRecord] = []
    held = asyncio.Event()
    base = [*script.activities(), *_task_activities(True, "g-1")]

    @activity.defn(name="record_attempt")
    async def record_attempt(record: AttemptRecord) -> None:
        recorded.append(record)

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request)
        if request.reason_kind == "paused_with_goal":
            held.set()
        return request.status

    replaced = {"record_attempt", "set_task_status"}
    workers = [a for a in base if _Definition.from_callable(a).name not in replaced] + [record_attempt, set_task_status]
    paused_at_start = (
        {"start_signal": "operator_message", "start_signal_args": [OperatorMessage(1, "", "pause")]} if paused else {}
    )
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[RunTask],
        activities=workers,
        max_heartbeat_throttle_interval=timedelta(milliseconds=50),
    ):
        handle = await env.client.start_workflow(
            RunTask.run,
            RunTaskInput(task="", repo="", task_id="t-ended"),
            id=workflow_id or f"run-task-ended-{uuid.uuid4().hex[:8]}",
            task_queue=QUEUE,
            **paused_at_start,
        )
        await asyncio.wait_for((held if paused else script.started).wait(), timeout=30)
        if paused:
            await _waiting(handle)
        if reason is None:
            await handle.cancel()
        else:
            await handle.cancel(reason=reason)
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()
    return statuses, recorded, script.runs, history


async def _waiting(handle: WorkflowHandle) -> None:
    """Waits until the workflow has nothing in flight: every activity it scheduled has completed, and so has its
    last workflow task. A paused task then waits for its goal to resume, which is where the test cancels it.

    The test learns that the task paused from inside its status write, before the write returns. A cancel sent
    then can meet the write's end while the cancel's workflow task is in flight. Temporal's server takes that: it
    records the write's end after the cancel request. The time-skipping test server refuses the workflow task,
    whose cancel names an activity it no longer holds (ACTIVITY_UNKNOWN), and never gives the workflow another."""
    for _ in range(600):
        events = (await handle.fetch_history()).events
        scheduled = {e.event_id for e in events if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED}
        completed = {
            e.activity_task_completed_event_attributes.scheduled_event_id
            for e in events
            if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_COMPLETED
        }
        if scheduled <= completed and events[-1].event_type == EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the paused task never came to wait for its goal to resume")


async def test_a_run_stopped_for_a_pull_request_merged_outside_is_counted_and_ends_the_task_closed(env):  # noqa: F811
    name = "patched-pr-ended-outside"
    statuses, recorded, _, history = await _stopped(
        env, pulls.cancel_reason("merged", PR_URL), workflow_id=f"run-task-{name}"
    )
    last = statuses[-1]
    assert (last.status, last.reason, last.pr_url, last.reason_kind) == (
        "closed",
        pulls.MERGED_REASON,
        PR_URL,
        "pull_merged_outside",
    )
    assert last.reason_facts == {"number": 7}
    # The run was stopped and what it spent counted, as for any cancel.
    assert [(r.attempt.spent_usd, r.attempt.detail) for r in recorded] == [("2.50", "canceled with its task")]
    if os.environ.get("MH_RECORD_HISTORIES") and not (HISTORIES / f"{name}.json").exists():
        (HISTORIES / f"{name}.json").write_text(_public(history.to_json()))


async def test_a_pull_request_closed_outside_ends_the_task_canceled_as_closed_and_not_retaken(env):  # noqa: F811
    statuses, recorded, _, _ = await _stopped(env, pulls.cancel_reason("closed", PR_URL))
    last = statuses[-1]
    assert (last.status, last.reason, last.reason_kind) == ("canceled", pulls.CLOSED_REASON, "pull_closed_outside")
    # The reason the goal's sweep reads to leave the task alone: a person closed its pull request.
    from meta_harness.planner.sweep import PULL_REQUEST_CLOSED_REASON

    assert last.reason == PULL_REQUEST_CLOSED_REASON
    assert len(recorded) == 1


async def test_a_task_of_a_paused_goal_waiting_to_go_on_ends_as_merged(env):  # noqa: F811
    name = "patched-pr-ended-outside-paused"
    statuses, recorded, runs, history = await _stopped(
        env, pulls.cancel_reason("merged", PR_URL), paused=True, workflow_id=f"run-task-{name}"
    )
    assert runs == [], "no run started while its goal was paused"
    assert [s.reason_kind for s in statuses][-2:] == ["paused_with_goal", "pull_merged_outside"]
    assert statuses[-1].status == "closed" and recorded == []
    if os.environ.get("MH_RECORD_HISTORIES") and not (HISTORIES / f"{name}.json").exists():
        (HISTORIES / f"{name}.json").write_text(_public(history.to_json()))


async def test_any_other_cancel_still_ends_the_task_canceled(env):  # noqa: F811
    statuses, _, _, _ = await _stopped(env, None)
    assert (statuses[-1].status, statuses[-1].reason_kind) == ("canceled", "run_canceled")
    statuses, _, _, _ = await _stopped(env, "an operator asked")
    assert (statuses[-1].status, statuses[-1].reason_kind) == ("canceled", "run_canceled")


def test_a_cancel_reason_names_the_end_and_its_pull_request():
    assert pulls.ended_outside(pulls.cancel_reason("merged", PR_URL)) == ("merged", PR_URL)
    assert pulls.ended_outside(pulls.cancel_reason("closed", PR_URL)) == ("closed", PR_URL)
    assert pulls.ended_outside("") == ("", "")
    assert pulls.ended_outside(None) == ("", "")
    assert pulls.ended_outside(f"{pulls.ENDED_OUTSIDE}:open:{PR_URL}") == ("", "")
