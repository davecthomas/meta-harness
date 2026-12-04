"""Pausing a goal: its task's coding run stops after its turn, keeps its work unpublished, holds while the goal is
paused, and goes on from that work on resume (VL-15196)."""

import asyncio
import dataclasses
import os

from temporalio import activity
from temporalio.activity import _Definition
from temporalio.worker import Worker

from meta_harness.run_service.shared import (
    DeliverRequest,
    HarnessRequest,
    OperatorMessage,
    RunTaskInput,
    TaskStatusRequest,
)
from meta_harness.run_service.workflows import RESUMED, STOPPED_BY_OPERATOR, RunTask

from .test_replay import HISTORIES, _public, _task_activities
from .test_review_loop import CLEAN, QUEUE, Script, env  # noqa: F401 - env is a fixture


async def test_a_paused_goal_stops_the_coding_run_after_its_turn_and_resume_goes_on_from_its_work(env):  # noqa: F811
    script = Script(verdicts=[CLEAN])
    runs: list[HarnessRequest] = []
    stops: list[DeliverRequest] = []
    kept: list[str] = []
    statuses: list[str] = []
    stopped = asyncio.Event()
    held = asyncio.Event()
    activities = [*script.activities(), *_task_activities(True, "")]
    original = next(a for a in activities if _Definition.from_callable(a).name == "run_harness")
    status_activity = next(a for a in activities if _Definition.from_callable(a).name == "set_task_status")

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest):
        runs.append(request)
        result = await original(request)
        if len(runs) == 1:
            # The first run is in progress when the goal is paused: it stops after its turn.
            await asyncio.wait_for(stopped.wait(), timeout=30)
            return dataclasses.replace(result, end_reason=STOPPED_BY_OPERATOR)
        return result

    @activity.defn(name="deliver_message")
    async def deliver_message(request: DeliverRequest) -> str:
        stops.append(request)
        stopped.set()
        return "stopping after this turn"

    @activity.defn(name="keep_paused_work")
    async def keep_paused_work(run_id: str) -> bool:
        kept.append(run_id)
        return True

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request.reason_kind or "")
        if request.reason_kind == "paused_with_goal":
            held.set()
        return await status_activity(request)

    replaced = {"run_harness", "deliver_message", "keep_paused_work", "set_task_status"}
    activities = [a for a in activities if _Definition.from_callable(a).name not in replaced]
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[RunTask],
        activities=[*activities, run_harness, deliver_message, keep_paused_work, set_task_status],
    ):
        handle = await env.client.start_workflow(
            RunTask.run,
            RunTaskInput(task="", repo="", task_id="t-pause"),
            id="run-task-patched-goal-pause",
            task_queue=QUEUE,
        )
        for _ in range(200):
            if await handle.query(RunTask.current_run_id):
                break
            await asyncio.sleep(0.05)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="", when="pause"))
        await asyncio.wait_for(held.wait(), timeout=30)
        # While paused, no other run starts.
        assert len(runs) == 1
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=2, text="", when="resume"))
        await handle.result()
        history = await handle.fetch_history()

    assert [s.message.when for s in stops] == ["stop"] and stops[0].run_id.endswith(":run-1")
    assert kept == [runs[0].run_id]
    assert "paused_with_goal" in statuses and "resumed_with_goal" in statuses
    # The next run goes on from the paused run's work, and is told so.
    assert runs[1].from_run == runs[0].run_id
    assert runs[1].prompt.startswith(RESUMED)
    if os.environ.get("MH_RECORD_HISTORIES") and not (HISTORIES / "patched-goal-pause.json").exists():
        (HISTORIES / "patched-goal-pause.json").write_text(_public(history.to_json()))


async def test_a_paused_review_goes_on():
    """A review, a check run or a merge is not a run a pause stops."""
    from meta_harness.run_service.workflows import PAUSES

    assert "review" not in PAUSES and set(PAUSES) == {"task", "fix"}
