"""A task whose pull request merged or closed outside Muxxy: the Task Manager cancels its run with a reason that says
so, and the run stops, is counted, and ends the task as that end: closed as merged, or canceled as closed without
merging (supervisor/pulls.py). Any other cancel still ends the task canceled."""

import asyncio
import os
import uuid
from dataclasses import replace
from datetime import timedelta

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowFailureError
from temporalio.worker import Worker

from meta_harness.run_service.resume_activities import ResumeState
from meta_harness.run_service.shared import (
    AttemptRecord,
    OperatorMessage,
    RunTaskInput,
    TaskSpec,
    TaskStatusRequest,
)
from meta_harness.run_service.workflows import RunTask
from meta_harness.supervisor import pulls

from . import waits
from .test_replay import HISTORIES, _public, _task_activities
from .test_resume import _open
from .test_review_loop import QUEUE, REPO, Script, env  # noqa: F401 - env is a fixture

PR_URL = f"https://github.com/{REPO}/pull/7"


async def _stopped(
    env,  # noqa: F811 - the fixture
    reason: str | None,
    paused: bool = False,
    workflow_id: str = "",
    stood: tuple[str, str] | None = None,
    resumed: ResumeState | None = None,
):
    """Starts a task whose run goes on until it is canceled, or whose goal is paused before its run starts, and
    cancels it with `reason` (None: a cancel with none) as the run goes on or as the task waits for its goal.
    stood: where the Task Manager saw the pull request stand, sent before the cancel. resumed: the pull request the
    task goes on at, whose review is the run that goes on.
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

    @activity.defn(name="load_task")
    async def load_task(task_id: str) -> TaskSpec:
        return TaskSpec(
            task_id=task_id,
            status="queued",
            repo=REPO,
            title="Fix the bug",
            description="The bug is in app.py.",
            checks=["pytest -q"],
            pin="",
            floor="",
            ceiling="",
            spend_limit_usd="10.00",
            closes="owner/repo#1",
            resume="review",
            retries=1,
        )

    @activity.defn(name="resume_state")
    async def resume_state(task_id: str) -> ResumeState:
        assert resumed is not None
        return resumed

    ours = [record_attempt, set_task_status, *((load_task, resume_state) if resumed is not None else ())]
    replaced = {_Definition.from_callable(a).name for a in ours}
    workers = [a for a in base if _Definition.from_callable(a).name not in replaced] + ours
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
            # The test learns of the pause inside the status write. The cancel waits until that write has ended
            # and the task waits for its goal (waits.settled says why).
            await waits.settled(handle)
        if stood is not None:
            await handle.signal("pull_stood", args=list(stood))
        if reason is None:
            await handle.cancel()
        else:
            await handle.cancel(reason=reason)
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()
    return statuses, recorded, script.runs, history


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


async def test_the_end_says_the_commit_a_person_pushed_before_they_closed_the_pull_request(env):  # noqa: F811
    # The run reviews c5, whose work stands at c4. A person pushed c6 and closed it, and only the Task Manager saw c6.
    name = "patched-pr-ended-outside-stood"
    at_c5 = replace(_open(), work_sha="c4")
    closed = pulls.cancel_reason("closed", PR_URL)
    statuses, _, _, history = await _stopped(
        env, closed, workflow_id=f"run-task-{name}", stood=("c6", "c6"), resumed=at_c5
    )
    last = statuses[-1]
    assert (last.status, last.reason_kind, last.pull_head, last.work_sha) == (
        "canceled",
        "pull_closed_outside",
        "c6",
        "c6",
    )
    assert (statuses[-2].pull_head, statuses[-2].work_sha) == ("c5", "c4")
    if os.environ.get("MH_RECORD_HISTORIES") and not (HISTORIES / f"{name}.json").exists():
        (HISTORIES / f"{name}.json").write_text(_public(history.to_json()))


@pytest.mark.parametrize("stood", (None, ("c5", "c5")), ids=("nothing seen", "the same head"))
async def test_the_end_keeps_the_work_the_run_knows_of_the_head_it_knows(env, stood):  # noqa: F811
    # The Task Manager cannot always tell that a head only brought the base in, and the run saw each commit come in.
    at_c5 = replace(_open(), work_sha="c4")
    statuses, _, _, _ = await _stopped(env, pulls.cancel_reason("closed", PR_URL), stood=stood, resumed=at_c5)
    assert (statuses[-1].status, statuses[-1].pull_head, statuses[-1].work_sha) == ("canceled", "c5", "c4")


async def test_the_end_of_a_run_with_no_loop_yet_says_what_the_task_manager_saw(env):  # noqa: F811
    statuses, _, _, _ = await _stopped(env, pulls.cancel_reason("closed", PR_URL), stood=("c6", "c5"))
    assert (statuses[-1].status, statuses[-1].pull_head, statuses[-1].work_sha) == ("canceled", "c6", "c5")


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
