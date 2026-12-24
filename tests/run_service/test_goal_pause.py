"""Pausing a goal: its task's coding run stops after its turn, keeps its work unpublished, holds while the goal is
paused, and goes on from that work on resume (VL-15196).

Each test acts on what the workflow did, as the stand-in activities record it: the pause is sent once the run it
is about has started (or, before it starts, once its prompt is being recorded), and the resume once the task said
it holds for its goal. A query of the run in progress is no such sign: the workflow names its next run before that
run starts, so a pause sent then found no run to stop."""

import asyncio
import dataclasses
import os
from decimal import Decimal

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowFailureError, WorkflowHistory
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from meta_harness.run_service.activities import NOT_TAKEN
from meta_harness.run_service.prompt_activities import RunPromptRecord
from meta_harness.run_service.shared import (
    DeliverRequest,
    HarnessRequest,
    OperatorMessage,
    RouteRequest,
    RouteResult,
    RunTaskInput,
    TaskSpec,
    TaskStatusRequest,
    run_id_for,
)
from meta_harness.run_service.workflows import RESUMED, STOPPED_BY_OPERATOR, RunTask
from meta_harness.supervisor import failures

from . import waits
from .test_replay import HISTORIES, _public, _task_activities
from .test_review_loop import AUTHOR, CHANGES, CLEAN, QUEUE, REVIEWER_B, Script, env  # noqa: F401 - env is a fixture
from .waits import beating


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
    # Each time the stop was offered to the run, taken or not, and the pull requests opened before the resume.
    offers: list[DeliverRequest] = dataclasses.field(default_factory=list)
    published: int = 0


async def _paused_at(
    env: WorkflowEnvironment,  # noqa: F811 - env is the fixture
    at: int,
    stop: bool,
    name: str,
    verdicts: tuple[dict | None, ...] = (CHANGES, CLEAN),
    starting: bool = False,
    sandbox_starts: bool = False,
) -> Paused:
    """Runs a task, pausing its goal while run number `at` is in progress and resuming it once the task holds.

    verdicts: the reviews' verdicts in order; the default's first review asks for a fix, so run 3 is a fix run.
    stop: run `at` is a coding or fix run, which stops after its turn; else it is a review, which goes on.
    starting: the pause comes while run `at`'s prompt is recorded, before the run starts.
    sandbox_starts: the pause comes after run `at` started and before its sandbox answers, so the first offer of
    its stop is not taken. A run that no stop reaches goes on to its end."""
    script = Script(verdicts=list(verdicts), fix_commits=["c1"])
    runs: list[HarnessRequest] = []
    prompts: list[RunPromptRecord] = []
    stops: list[DeliverRequest] = []
    offers: list[DeliverRequest] = []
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
            if not await beating(go):
                # No stop reached the run, so it went on to its end.
                return result
            return dataclasses.replace(result, end_reason=STOPPED_BY_OPERATOR) if stop else result
        return result

    @activity.defn(name="deliver_message")
    async def deliver_message(request: DeliverRequest) -> str:
        offers.append(request)
        if sandbox_starts and len(offers) == 1:
            # As deliver_message answers while the run's sandbox starts: no container is running yet.
            return f"{NOT_TAKEN}: no sandbox for {request.run_id} is running"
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
        before, published = len(runs), len(script.publish_requests)
        paused = False
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=2, text="", when="resume"))
        await handle.result()
        history = await handle.fetch_history()
    return Paused(runs, stops, kept, statuses, before, history, offers, published)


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


async def test_a_pause_while_the_runs_sandbox_starts_stops_the_run_after_its_turn(env):  # noqa: F811
    """The pause comes after the run started and before its sandbox answers. Its stop found no sandbox and was
    dropped as if the run had ended, so the run went on and opened a pull request while its goal was paused."""
    name = "patched-message-waits-for-run-pause"
    paused = await _paused_at(env, 1, stop=True, name=name, verdicts=(CLEAN,), sandbox_starts=True)

    run = paused.runs[0].run_id
    assert [r.run_id for r in paused.runs].count(run) == 1, "the run started once, and its wait did not end it"
    assert [(o.run_id, o.message.when) for o in paused.offers[:2]] == [(run, "stop"), (run, "stop")]
    assert [s.run_id for s in paused.stops] == [run], "the stop reached the run once its sandbox answered"
    assert paused.kept == [run] and paused.before == 1
    assert paused.published == 0, "no pull request opens while the goal is paused"
    assert paused.runs[1].from_run == run and paused.runs[1].prompt.startswith(RESUMED)
    _record(name, paused.history)


async def test_a_resume_before_the_runs_sandbox_takes_the_pauses_stop_withdraws_it(env):  # noqa: F811
    """The pause and its resume both come while the run's sandbox starts. Once the goal runs again its stop is not
    sent, so the run goes on to its end and keeps nothing for a resume."""
    name = "patched-message-waits-for-run-resumed"
    script = Script(verdicts=[CLEAN])
    runs: list[HarnessRequest] = []
    offers: list[DeliverRequest] = []
    taken: list[DeliverRequest] = []
    kept: list[str] = []
    statuses: list[str] = []
    started, offered, up, go = asyncio.Event(), asyncio.Event(), asyncio.Event(), asyncio.Event()
    activities = [*script.activities(), *_task_activities(True, "")]
    by_name = {_Definition.from_callable(a).name: a for a in activities}

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest):
        runs.append(request)
        result = await by_name["run_harness"](request)
        if len(runs) == 1:
            started.set()
            if not await beating(go):
                return result
            stopped = any(t.message.when == "stop" for t in taken)
            return dataclasses.replace(result, end_reason=STOPPED_BY_OPERATOR) if stopped else result
        return result

    @activity.defn(name="deliver_message")
    async def deliver_message(request: DeliverRequest) -> str:
        offers.append(request)
        offered.set()
        if not up.is_set():
            return f"{NOT_TAKEN}: no sandbox for {request.run_id} is running"
        taken.append(request)
        go.set()
        return "delivered"

    @activity.defn(name="keep_paused_work")
    async def keep_paused_work(run_id: str) -> bool:
        kept.append(run_id)
        return True

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request.reason_kind or "")
        return await by_name["set_task_status"](request)

    replaced = {"run_harness", "deliver_message", "keep_paused_work", "set_task_status"}
    activities = [a for a in activities if _Definition.from_callable(a).name not in replaced]
    activities += [run_harness, deliver_message, keep_paused_work, set_task_status]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities):
        handle = await env.client.start_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id=f"t-{name}"), id=f"run-task-{name}", task_queue=QUEUE
        )
        await asyncio.wait_for(started.wait(), timeout=30)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="", when="pause"))
        await asyncio.wait_for(offered.wait(), timeout=30)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=2, text="", when="resume"))
        # Messages are handed over in order, so this one is offered once the stop before it is settled.
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=3, text="Go on.", when="next_turn"))
        up.set()
        await handle.result()
        history = await handle.fetch_history()

    assert offers[0].message.when == "stop", "the pause sent the run its stop"
    assert [t.message.when for t in taken] == ["next_turn"], "the stop was withdrawn, and the message after it went"
    assert kept == [] and "paused_with_goal" not in statuses
    assert [r.run_id for r in runs].count(runs[0].run_id) == 1, "the run started once, and its wait did not end it"
    assert len(runs) > 1 and runs[1].from_run == "", "the run went on to its end, and nothing waits for a resume"
    _record(name, history)


async def test_a_message_to_a_run_that_holds_for_its_paused_goal_reaches_it_once_it_starts(env):  # noqa: F811
    """The run is named and its prompt recorded, so the message is taken, and the run holds for its paused goal.
    The message is offered once, waits without asking again while the goal is paused, and reaches the run once it
    starts."""
    script = Script(verdicts=[CLEAN])
    prompts: list[RunPromptRecord] = []
    offers: list[tuple[DeliverRequest, bool]] = []
    taken: list[DeliverRequest] = []
    recording, offered, go, held, resuming, running, reached = (asyncio.Event() for _ in range(7))
    activities = [*script.activities(), *_task_activities(True, "")]
    by_name = {_Definition.from_callable(a).name: a for a in activities}

    @activity.defn(name="record_prompt")
    async def record_prompt(record: RunPromptRecord) -> None:
        prompts.append(record)
        if len(prompts) == 1:
            recording.set()
            await asyncio.wait_for(go.wait(), timeout=30)

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest):
        result = await by_name["run_harness"](request)
        if not running.is_set():
            running.set()
            await beating(reached)
        return result

    @activity.defn(name="deliver_message")
    async def deliver_message(request: DeliverRequest) -> str:
        offers.append((request, resuming.is_set()))
        offered.set()
        if not running.is_set():
            return f"{NOT_TAKEN}: no sandbox for {request.run_id} is running"
        taken.append(request)
        reached.set()
        return "delivered"

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        if request.reason_kind == "paused_with_goal":
            held.set()
        return await by_name["set_task_status"](request)

    replaced = {"record_prompt", "run_harness", "deliver_message", "set_task_status"}
    activities = [a for a in activities if _Definition.from_callable(a).name not in replaced]
    activities += [record_prompt, run_harness, deliver_message, set_task_status]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities):
        handle = await env.client.start_workflow(
            RunTask.run,
            RunTaskInput(task="", repo="", task_id="t-patched-message-waits-for-run-held"),
            id="run-task-patched-message-waits-for-run-held",
            task_queue=QUEUE,
        )
        await asyncio.wait_for(recording.wait(), timeout=30)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="", when="pause"))
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=5, text="Go on.", when="next_turn"))
        await asyncio.wait_for(offered.wait(), timeout=30)
        go.set()
        await asyncio.wait_for(held.wait(), timeout=30)
        # The goal stays paused a while: no run is in progress to time out, and an offer made again would show.
        await env.sleep(30)
        resuming.set()
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=2, text="", when="resume"))
        await handle.result()
        history = await handle.fetch_history()

    assert [after for _, after in offers].count(False) == 1, "no offer is made again while the run holds"
    assert [(t.message.message_id, t.run_id) for t in taken] == [(5, prompts[0].run_id)]
    _record("patched-message-waits-for-run-held", history)


def parallel(activities: list) -> list:
    """A task's activities with its task asking for two attempts at once, on two candidates of its tier."""
    by_name = {_Definition.from_callable(a).name: a for a in activities}

    @activity.defn(name="load_task")
    async def load_task(task_id: str) -> TaskSpec:
        spec = await by_name["load_task"](task_id)
        spec.attempts = 2
        return spec

    @activity.defn(name="route")
    async def route(request: RouteRequest) -> RouteResult:
        result = await by_name["route"](request)
        result.candidates = [AUTHOR, REVIEWER_B]
        return result

    kept = [a for a in activities if _Definition.from_callable(a).name not in ("load_task", "route")]
    return [*kept, load_task, route]


async def test_a_pause_while_parallel_attempts_run_stops_each_and_each_goes_on_from_its_own_work(env):  # noqa: F811
    """A task makes two attempts at once. The workflow named no run in progress while they ran, so a pause stopped
    neither: each ran on and spent its share, and one that finished alone opened its pull request while the goal
    was paused."""
    name = "patched-every-run-in-progress"
    first = [run_id_for(f"run-task-{name}", n) for n in (1, 2)]
    script = Script(verdicts=[CLEAN])
    runs: list[HarnessRequest] = []
    stops: list[DeliverRequest] = []
    kept: list[str] = []
    statuses: list[TaskStatusRequest] = []
    stopped = {run_id: asyncio.Event() for run_id in first}
    both, held, to_pick = asyncio.Event(), asyncio.Event(), asyncio.Event()
    activities = parallel([*script.activities(), *_task_activities(True, "")])
    by_name = {_Definition.from_callable(a).name: a for a in activities}

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest):
        runs.append(request)
        result = await by_name["run_harness"](request)
        if request.run_id not in stopped:
            return result
        if set(first) <= {r.run_id for r in runs}:
            both.set()
        if not await beating(stopped[request.run_id]):
            # No stop reached the attempt, so it ran to its end.
            return result
        return dataclasses.replace(result, end_reason=STOPPED_BY_OPERATOR)

    @activity.defn(name="deliver_message")
    async def deliver_message(request: DeliverRequest) -> str:
        stops.append(request)
        if request.run_id in stopped:
            stopped[request.run_id].set()
        return "stopping after this turn"

    @activity.defn(name="keep_paused_work")
    async def keep_paused_work(run_id: str) -> bool:
        kept.append(run_id)
        return True

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request)
        if request.reason_kind == "paused_with_goal":
            held.set()
        if request.reason_kind == "attempts_to_pick":
            to_pick.set()
        return request.status

    replaced = {"run_harness", "deliver_message", "keep_paused_work", "set_task_status"}
    activities = [a for a in activities if _Definition.from_callable(a).name not in replaced]
    activities += [run_harness, deliver_message, keep_paused_work, set_task_status]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities):
        handle = await env.client.start_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id=f"t-{name}"), id=f"run-task-{name}", task_queue=QUEUE
        )
        await asyncio.wait_for(both.wait(), timeout=30)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="", when="pause"))
        await asyncio.wait_for(held.wait(), timeout=30)
        await waits.until(lambda: len(kept) == 2, "both attempts' work kept")
        before, published = len(runs), len(script.publish_requests)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=2, text="", when="resume"))
        await asyncio.wait_for(to_pick.wait(), timeout=30)
        picking = next(s for s in statuses if s.reason_kind == "attempts_to_pick")
        pick = picking.reason_facts["attempts"][-1]
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=3, text=str(pick), when="choose"))
        result = await handle.result()
        history = await handle.fetch_history()

    assert sorted((s.run_id, s.message.when) for s in stops) == [(run_id, "stop") for run_id in first]
    assert sorted(kept) == first, "each attempt's work is kept"
    assert before == 2 and published == 0, "no run starts and no pull request opens while the goal is paused"
    kinds = [s.reason_kind for s in statuses]
    assert kinds.count("paused_with_goal") == 1 and kinds.count("resumed_with_goal") == 1, "the task holds once"
    # Each attempt goes on from its own work, on its own candidate, told it was paused, with what is left of its
    # $5 share after its paused run spent $1.
    by_run = {r.run_id: r for r in runs}
    again = [by_run[run_id_for(f"run-task-{name}", n)] for n in (3, 4)]
    assert sorted(r.from_run for r in again) == first
    for run in again:
        assert run.candidate == by_run[run.from_run].candidate and run.prompt.startswith(RESUMED)
        assert Decimal(run.spend_limit_usd) == Decimal("4")
    assert picking.reason_facts["attempts"] == [3, 4], "the attempts that went on are numbered after the first two"
    decisions = {a.run_id: a.decision for a in result.attempts}
    assert [decisions[run_id_for(f"run-task-{name}", n)] for n in (1, 2, 3, 4)] == ["paused"] * 2 + ["finished"] * 2
    assert script.publish_requests[0].run_id == run_id_for(f"run-task-{name}", pick)
    # Four coding runs and the review, $1 each: the paused runs' spend counts.
    assert Decimal(result.spent_usd) == Decimal("5")
    _record(name, history)


async def test_parallel_attempts_that_a_pause_left_with_too_little_to_go_on_end_for_want_of_it(env):  # noqa: F811
    """Each attempt spent its share before its goal was paused, so neither goes on. They stopped for want of money,
    and no outage or limit of their own ended them."""
    script = Script(run_cost="4.99")
    statuses: list[TaskStatusRequest] = []
    stop, held = asyncio.Event(), asyncio.Event()
    activities = parallel([*script.activities(), *_task_activities(True, "")])
    by_name = {_Definition.from_callable(a).name: a for a in activities}

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest):
        result = await by_name["run_harness"](request)
        assert await beating(stop), "the pause stops each attempt"
        return dataclasses.replace(result, end_reason=STOPPED_BY_OPERATOR)

    @activity.defn(name="deliver_message")
    async def deliver_message(request: DeliverRequest) -> str:
        stop.set()
        return "stopping after this turn"

    @activity.defn(name="keep_paused_work")
    async def keep_paused_work(run_id: str) -> bool:
        return True

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request)
        if request.reason_kind == "paused_with_goal":
            held.set()
        return request.status

    replaced = {"run_harness", "deliver_message", "keep_paused_work", "set_task_status"}
    activities = [a for a in activities if _Definition.from_callable(a).name not in replaced]
    activities += [run_harness, deliver_message, keep_paused_work, set_task_status]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities):
        handle = await env.client.start_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id="t-spent"), id="run-task-t-spent", task_queue=QUEUE
        )
        await waits.until(lambda: len(script.runs) == 2, "both attempts running")
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="", when="pause"))
        await asyncio.wait_for(held.wait(), timeout=30)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=2, text="", when="resume"))
        with pytest.raises(WorkflowFailureError):
            await handle.result()

    end = statuses[-1]
    assert (end.status, end.reason_kind) == ("failed", "no_attempt_finished")
    assert end.reason_facts == {"count": 2, "attempts": [1, 2], "attempts_cause": failures.NO_GRANT}


async def test_a_pause_after_a_stopped_run_failed_still_stops_the_next_coding_run(env):  # noqa: F811
    """A run asked to stop for a pause failed before it ended its turn. The workflow kept it as the run stopping,
    and while it did, a later pause sent no stop at all: the next coding run went on and opened its pull request
    while its goal was paused."""
    name = "pause-after-failed-stop"
    script = Script(verdicts=[CLEAN])
    runs: list[HarnessRequest] = []
    stops: list[DeliverRequest] = []
    kept: list[str] = []
    statuses: list[str] = []
    started = {n: asyncio.Event() for n in (1, 2)}
    stopped = {n: asyncio.Event() for n in (1, 2)}
    held = [asyncio.Event(), asyncio.Event()]
    activities = parallel([*script.activities(), *_task_activities(True, "")])
    by_name = {_Definition.from_callable(a).name: a for a in activities}

    @activity.defn(name="load_task")
    async def load_task(task_id: str) -> TaskSpec:
        # One run at a time, on the two candidates the route gives.
        spec = await by_name["load_task"](task_id)
        spec.attempts = 1
        return spec

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest):
        runs.append(request)
        result = await by_name["run_harness"](request)
        n = len(runs)
        if n not in started:
            return result
        started[n].set()
        if not await beating(stopped[n]):
            return result
        if n == 1:
            # The run lost a service it was given before its turn ended: the next candidate goes on.
            raise ApplicationError("the run's model service went away", type="ServiceLost", non_retryable=True)
        return dataclasses.replace(result, end_reason=STOPPED_BY_OPERATOR)

    @activity.defn(name="deliver_message")
    async def deliver_message(request: DeliverRequest) -> str:
        stops.append(request)
        stopped[len(runs)].set()
        return "stopping after this turn"

    @activity.defn(name="keep_paused_work")
    async def keep_paused_work(run_id: str) -> bool:
        kept.append(run_id)
        return True

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request.reason_kind or "")
        if request.reason_kind == "paused_with_goal":
            held[statuses.count("paused_with_goal") - 1].set()
        return request.status

    replaced = {"load_task", "run_harness", "deliver_message", "keep_paused_work", "set_task_status"}
    activities = [a for a in activities if _Definition.from_callable(a).name not in replaced]
    activities += [load_task, run_harness, deliver_message, keep_paused_work, set_task_status]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities):
        handle = await env.client.start_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id=f"t-{name}"), id=f"run-task-{name}", task_queue=QUEUE
        )
        await asyncio.wait_for(started[1].wait(), timeout=30)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="", when="pause"))
        # The next run holds for the paused goal, and starts once it resumes.
        await asyncio.wait_for(held[0].wait(), timeout=30)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=2, text="", when="resume"))
        await asyncio.wait_for(started[2].wait(), timeout=30)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=3, text="", when="pause"))
        await asyncio.wait_for(held[1].wait(), timeout=30)
        published = len(script.publish_requests)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=4, text="", when="resume"))
        await handle.result()

    assert [s.run_id for s in stops] == [runs[0].run_id, runs[1].run_id], "each pause stopped the run in progress"
    assert kept == [runs[1].run_id] and published == 0, "the second run's work holds, and nothing is published"
    assert runs[2].from_run == runs[1].run_id and runs[2].prompt.startswith(RESUMED)
