"""Pausing a goal: its task's coding run stops after its turn, keeps its work unpublished, holds while the goal is
paused, and goes on from that work on resume (VL-15196).

Each test acts on what the workflow did, as the stand-in activities record it: the pause is sent once the run it
is about has started (or, before it starts, once its prompt is being recorded), and the resume once the task said
it holds for its goal. A query of the run in progress is no such sign: the workflow names its next run before that
run starts, so a pause sent then found no run to stop."""

import asyncio
import dataclasses
import os

from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowHistory
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from meta_harness.run_service.prompt_activities import RunPromptRecord
from meta_harness.run_service.shared import (
    DeliverRequest,
    HarnessRequest,
    OperatorMessage,
    RunTaskInput,
    TaskStatusRequest,
)
from meta_harness.run_service.workflows import RESUMED, STOPPED_BY_OPERATOR, RunTask

from .test_replay import HISTORIES, _public, _task_activities
from .test_review_loop import CHANGES, CLEAN, QUEUE, Script, env  # noqa: F401 - env is a fixture


@dataclasses.dataclass
class Paused:
    """What a task did when its goal was paused: the runs it started, the stops it delivered, the runs whose work
    it kept, the status kinds it recorded, how many runs had started when it held for its goal, and its history."""

    runs: list[HarnessRequest]
    stops: list[DeliverRequest]
    kept: list[str]
    statuses: list[str]
    before: int
    history: WorkflowHistory = dataclasses.field(repr=False)


async def _paused_at(
    env: WorkflowEnvironment,  # noqa: F811 - env is the fixture
    at: int,
    stop: bool,
    name: str,
    verdicts: tuple[dict | None, ...] = (CHANGES, CLEAN),
    starting: bool = False,
) -> Paused:
    """Runs a task, pausing its goal while run number `at` is in progress and resuming it once the task holds.

    verdicts: the reviews' verdicts in order; the default's first review asks for a fix, so run 3 is a fix run.
    stop: run `at` is a coding or fix run, which stops after its turn; else it is a review, which goes on.
    starting: the pause comes while run `at`'s prompt is recorded, before the run starts."""
    script = Script(verdicts=list(verdicts), fix_commits=["c1"])
    runs: list[HarnessRequest] = []
    prompts: list[RunPromptRecord] = []
    stops: list[DeliverRequest] = []
    kept: list[str] = []
    statuses: list[str] = []
    reached, go, held = asyncio.Event(), asyncio.Event(), asyncio.Event()
    # Whether the goal is paused, as the test last told the workflow.
    paused = False
    activities = [*script.activities(), *_task_activities(True, "")]
    original = next(a for a in activities if _Definition.from_callable(a).name == "run_harness")
    status_activity = next(a for a in activities if _Definition.from_callable(a).name == "set_task_status")

    @activity.defn(name="record_prompt")
    async def record_prompt(record: RunPromptRecord) -> None:
        prompts.append(record)
        if starting and len(prompts) == at:
            reached.set()
            await asyncio.wait_for(go.wait(), timeout=30)

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest):
        runs.append(request)
        if paused:
            # A run started while its goal is paused: the test stops waiting for the hold, and its count fails.
            held.set()
        result = await original(request)
        if not starting and len(runs) == at:
            reached.set()
            await asyncio.wait_for(go.wait(), timeout=30)
            return dataclasses.replace(result, end_reason=STOPPED_BY_OPERATOR) if stop else result
        return result

    @activity.defn(name="deliver_message")
    async def deliver_message(request: DeliverRequest) -> str:
        stops.append(request)
        go.set()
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

    replaced = {"record_prompt", "run_harness", "deliver_message", "keep_paused_work", "set_task_status"}
    activities = [a for a in activities if _Definition.from_callable(a).name not in replaced]
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[RunTask],
        activities=[*activities, record_prompt, run_harness, deliver_message, keep_paused_work, set_task_status],
    ):
        handle = await env.client.start_workflow(
            RunTask.run,
            RunTaskInput(task="", repo="", task_id=f"t-{name}"),
            id=f"run-task-{name}",
            task_queue=QUEUE,
        )
        await asyncio.wait_for(reached.wait(), timeout=30)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="", when="pause"))
        paused = True
        if starting or not stop:
            # The prompt's record ends, or the review goes on: what a stop would end, which a review is not sent.
            go.set()
        await asyncio.wait_for(held.wait(), timeout=30)
        before = len(runs)
        paused = False
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=2, text="", when="resume"))
        await handle.result()
        history = await handle.fetch_history()
    return Paused(runs, stops, kept, statuses, before, history)


def _record(name: str, history: WorkflowHistory) -> None:
    """Keeps the history of a path behind a patch for the replay test, as its docstring says."""
    if os.environ.get("MH_RECORD_HISTORIES") and not (HISTORIES / f"{name}.json").exists():
        (HISTORIES / f"{name}.json").write_text(_public(history.to_json()))


async def test_a_paused_goal_stops_the_coding_run_after_its_turn_and_resume_goes_on_from_its_work(env):  # noqa: F811
    name = "patched-goal-pause"
    paused = await _paused_at(env, 1, stop=True, name=name, verdicts=(CLEAN,))

    assert [s.message.when for s in paused.stops] == ["stop"] and paused.stops[0].run_id.endswith(":run-1")
    assert paused.kept == [paused.runs[0].run_id]
    assert "paused_with_goal" in paused.statuses and "resumed_with_goal" in paused.statuses
    # While paused, no other run starts.
    assert paused.before == 1
    # The next run goes on from the paused run's work, and is told so.
    assert paused.runs[1].from_run == paused.runs[0].run_id
    assert paused.runs[1].prompt.startswith(RESUMED)
    _record(name, paused.history)


async def test_a_pause_that_comes_as_the_coding_run_is_about_to_start_holds_it_until_the_goal_resumes(env):  # noqa: F811
    """The workflow names the run, then records its prompt, then starts it. A pause in that gap found no run in
    progress to stop, and the run started while its goal was paused and went on to its end."""
    name = "patched-goal-pause-before-run"
    paused = await _paused_at(env, 1, stop=True, name=name, verdicts=(CLEAN,), starting=True)

    assert paused.before == 0, "no run starts while its goal is paused"
    assert paused.stops == [] and paused.kept == [], "there was no run to stop, and no work to keep"
    assert paused.statuses.count("paused_with_goal") == 1 and "resumed_with_goal" in paused.statuses
    # The run starts once the goal resumes, from the start: there is no work to go on from.
    assert paused.runs[0].from_run == "" and not paused.runs[0].prompt.startswith(RESUMED)
    _record(name, paused.history)


async def test_a_paused_review_goes_on():
    """A review, a check run or a merge is not a run a pause stops."""
    from meta_harness.run_service.workflows import PAUSES

    assert "review" not in PAUSES and set(PAUSES) == {"task", "fix"}


async def test_a_review_in_progress_goes_on_and_the_fix_after_it_waits_for_the_resume(env):  # noqa: F811
    paused = await _paused_at(env, 2, stop=False, name="pause-2")
    assert paused.stops == [] and paused.kept == []
    # The review finished, and the fix run it asked for did not start until the goal resumed.
    assert paused.before == 2 and len(paused.runs) > 2
    assert paused.statuses.count("paused_with_goal") == 1 and "resumed_with_goal" in paused.statuses


async def test_a_fix_run_in_progress_stops_after_its_turn_and_goes_on_from_its_work(env):  # noqa: F811
    paused = await _paused_at(env, 3, stop=True, name="pause-3")
    runs = paused.runs
    assert [s.run_id for s in paused.stops] == [runs[2].run_id]
    assert paused.kept == [runs[2].run_id] and paused.before == 3
    # The next fix goes on from the paused one's work, on its branch, and is told so.
    assert runs[3].from_run == runs[2].run_id and runs[3].prompt.startswith(RESUMED)
    assert runs[3].branch == runs[2].branch and runs[3].merge_base == ""
