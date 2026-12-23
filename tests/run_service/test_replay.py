"""Running workflows survive a deploy: recorded RunTask histories replay against the current workflow code.

A deploy restarts the worker, and Temporal replays every running workflow's
history against the new code. A change to which activities, timers or
signals RunTask runs, or their order, no longer matches a history recorded
before it, and Temporal retries that workflow task without end. So a change
like that goes behind `workflow.patched` (AGENTS.md), and this test replays
the histories under tests/run_service/histories against the code as it is.

The histories are recorded from the review loop's scripted runs, on the
time-skipping test server. To add one after a workflow change that is meant
to be recorded (behind its patch), add its scenario to record_histories.py
and run:

    uv run pytest -q tests/run_service/record_histories.py

which records each scenario there that has no file yet. Some tests of this
folder record the run they check themselves, when their file is missing and
MH_RECORD_HISTORIES=1 is set. Recorded files are never rewritten: they are
the workflows a deploy would find running.
"""

import asyncio
import base64
import json
import logging
import re
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowHistory
from temporalio.worker import Replayer, Worker

from meta_harness.events import store
from meta_harness.run_service import task_activities, workflows
from meta_harness.run_service.activities import NOT_TAKEN
from meta_harness.run_service.budget_activities import BudgetHold, GoalBudget
from meta_harness.run_service.prompt_activities import RunPromptRecord
from meta_harness.run_service.shared import (
    AttemptRecord,
    DeliverRequest,
    HarnessRequest,
    OperatorMessage,
    PublishedRecord,
    RouteRecord,
    RunTaskInput,
    SlotRequest,
    TaskSpec,
    TaskStatusRequest,
)
from meta_harness.run_service.workflows import RunTask

from .test_review_loop import CHANGES, CLEAN, LIMIT_LOW, NEEDS_FIRST, QUEUE, REPO, Script, env  # noqa: F401 - env is a fixture
from .waits import beating

HISTORIES = Path(__file__).with_name("histories")


def stored_attempt(record: AttemptRecord) -> None:
    """What the event service does with a run's attempt_finished: it refuses a payload its schema version does not
    allow, and the record activity fails with it. So a decision the workflow records and the event lacks fails here
    as it failed in production (a paused run's, before attempt_finished v2)."""
    store.validate(
        store.NewEvent(
            event_id=uuid.uuid4(),
            event_type="attempt_finished",
            schema_version=task_activities.ATTEMPT_FINISHED_VERSION,
            time_utc=datetime.now(UTC),
            source="run",
            payload=task_activities.attempt_finished(record),
        )
    )


def free_slots() -> list:
    """Stand-ins for the scheduler's sandbox slots, with one free for every run that asks."""

    @activity.defn(name="ask_run_slot")
    async def ask_run_slot(request: SlotRequest) -> bool:
        return True

    @activity.defn(name="give_up_run_slot")
    async def give_up_run_slot(run_id: str) -> None:
        return None

    return [ask_run_slot, give_up_run_slot]


def _task_activities(review: bool, goal_id: str, task_type: str = "") -> list:
    """Stand-ins for the task service and the record activities, which a Task API task runs."""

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
            goal_id=goal_id,
            task_type=task_type,
        )

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        return request.status

    @activity.defn(name="record_route")
    async def record_route(record: RouteRecord) -> None:
        return None

    @activity.defn(name="record_attempt")
    async def record_attempt(record: AttemptRecord) -> None:
        stored_attempt(record)

    @activity.defn(name="record_published")
    async def record_published(record: PublishedRecord) -> None:
        return None

    @activity.defn(name="record_prompt")
    async def record_prompt(record: RunPromptRecord) -> None:
        return None

    @activity.defn(name="goal_budget")
    async def goal_budget(goal_id: str) -> GoalBudget:
        return GoalBudget()

    @activity.defn(name="budget_hold")
    async def budget_hold(hold: BudgetHold) -> None:
        return None

    return [
        *free_slots(),
        load_task,
        set_task_status,
        record_route,
        record_attempt,
        record_published,
        record_prompt,
        goal_budget,
        budget_hold,
    ]


def _histories() -> list[Path]:
    return sorted(HISTORIES.glob("*.json"))


def _public(history: str) -> str:
    """A recorded history as the public repo keeps it: the worker's identity (`<pid>@<hostname>`) and the
    checkout's path, which name the machine and account it was recorded on, are replaced."""
    text = json.dumps(json.loads(history), indent=1) + "\n"
    text = re.sub(r'("identity": ")[^"]*"', r'\g<1>1@worker"', text)
    text = re.sub(r"/[^\\\"\s]*/site-packages", "/venv/site-packages", text)
    return text.replace(str(Path(__file__).resolve().parents[2]) + "/", "/repo/")


def test_no_recorded_history_names_the_machine_it_was_recorded_on() -> None:
    for path in HISTORIES.glob("*.json"):
        text = path.read_text()
        assert set(re.findall(r'"identity": "([^"]*)"', text)) <= {"1@worker", ""}, path.name
        assert "/Users/" not in text and "/home/" not in text, path.name


@pytest.mark.parametrize("path", _histories(), ids=[p.stem for p in _histories()])
async def test_a_recorded_history_replays_against_the_current_workflow(path):
    history = WorkflowHistory.from_json(f"run-task-{path.stem}", path.read_text())
    await Replayer(workflows=[RunTask]).replay_workflow(history)


def test_there_are_histories_to_replay():
    assert _histories(), f"no recorded histories in {HISTORIES}: record them as the module docstring says"


def _recorded_patches() -> set[str]:
    """The patch ids the recorded histories hold. A history holds a patch's marker only when the workflow reached
    `workflow.patched` and took the new path, and the marker's id is base64 in the file, so no grep finds it."""
    found = set()
    for path in _histories():
        for event in json.loads(path.read_text())["events"]:
            marker = event.get("markerRecordedEventAttributes") or {}
            if marker.get("markerName") == "core_patch":
                for payload in marker["details"]["patch-data"]["payloads"]:
                    found.add(json.loads(base64.b64decode(payload["data"]))["id"])
    return found


def test_every_patched_path_has_a_recorded_history():
    """AGENTS.md: a workflow change behind `workflow.patched` comes with a recorded history of its new path. A
    history whose run never reached the patch replays only the old path, and the replay test cannot tell."""
    source = Path(workflows.__file__).parent
    patched = {p for f in source.glob("*.py") for p in re.findall(r'workflow\.patched\("([^"]+)"\)', f.read_text())}
    missing = sorted(patched - _recorded_patches())
    assert patched and not missing, f"no history takes these patched paths, record one as the docstring says: {missing}"


async def test_an_operator_message_reaches_the_run_in_progress(env):  # noqa: F811 - env is the fixture imported above
    import asyncio

    from temporalio.activity import _Definition

    from meta_harness.run_service.shared import DeliverRequest, HarnessRequest, OperatorMessage

    script = Script(verdicts=[CLEAN])
    delivered: list[DeliverRequest] = []
    started, reached = asyncio.Event(), asyncio.Event()
    activities = [*script.activities(), *_task_activities(True, "")]
    original = next(a for a in activities if _Definition.from_callable(a).name == "run_harness")

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest):
        # The first run waits for the operator's message, so the message arrives while it is in progress.
        started.set()
        if not delivered:
            await asyncio.wait_for(reached.wait(), timeout=30)
        return await original(request)

    @activity.defn(name="deliver_message")
    async def deliver_message(request: DeliverRequest) -> str:
        delivered.append(request)
        reached.set()
        return "delivered"

    activities = [a for a in activities if _Definition.from_callable(a).name != "run_harness"]
    async with Worker(
        env.client, task_queue=QUEUE, workflows=[RunTask], activities=[*activities, run_harness, deliver_message]
    ):
        handle = await env.client.start_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id="t-msg"), id="run-task-t-msg", task_queue=QUEUE
        )
        # Sent once the run has started, as its own record says: the workflow names its next run before it starts.
        await asyncio.wait_for(started.wait(), timeout=30)
        await handle.signal(
            RunTask.operator_message, OperatorMessage(message_id=7, text="Use the existing helper.", when="next_turn")
        )
        await handle.result()

    assert [(d.message.message_id, d.message.text) for d in delivered] == [(7, "Use the existing helper.")]
    assert delivered[0].run_id.endswith(":run-1")


async def _message_while_the_sandbox_starts(
    env,  # noqa: F811 - env is the fixture imported above
    name: str,
    answers: bool,
) -> tuple[list[DeliverRequest], list[DeliverRequest]]:
    """Runs a task and sends an operator message once its first run has started, before the run's sandbox answers,
    so the first offer of the message is not taken. answers: the sandbox answers from the second offer on, and the
    run waits for the message; else it never answers, and the run ends after the first offer. Returns every offer
    and the offers the harness server took."""
    script = Script(verdicts=[CLEAN])
    offers: list[DeliverRequest] = []
    taken: list[DeliverRequest] = []
    started, offered, reached = asyncio.Event(), asyncio.Event(), asyncio.Event()
    activities = [*script.activities(), *_task_activities(True, "")]
    original = next(a for a in activities if _Definition.from_callable(a).name == "run_harness")

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest):
        if not started.is_set():
            started.set()
            assert await beating(reached if answers else offered)
        return await original(request)

    @activity.defn(name="deliver_message")
    async def deliver_message(request: DeliverRequest) -> str:
        offers.append(request)
        offered.set()
        if len(offers) == 1 or not answers:
            # As deliver_message answers while the run's sandbox starts: no container is running yet.
            return f"{NOT_TAKEN}: no sandbox for {request.run_id} is running"
        taken.append(request)
        reached.set()
        return "delivered"

    activities = [a for a in activities if _Definition.from_callable(a).name != "run_harness"]
    async with Worker(
        env.client, task_queue=QUEUE, workflows=[RunTask], activities=[*activities, run_harness, deliver_message]
    ):
        handle = await env.client.start_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id=f"t-{name}"), id=f"run-task-{name}", task_queue=QUEUE
        )
        await asyncio.wait_for(started.wait(), timeout=30)
        await handle.signal(
            RunTask.operator_message, OperatorMessage(message_id=7, text="Use the existing helper.", when="next_turn")
        )
        await handle.result()
    return offers, taken


async def test_a_message_sent_while_the_runs_sandbox_starts_reaches_the_run(env):  # noqa: F811 - the fixture
    """The message came after the run started and before its sandbox answered. It found no sandbox and was dropped
    as if the run had ended."""
    offers, taken = await _message_while_the_sandbox_starts(env, "msg-starting", answers=True)

    assert len(offers) == 2 and {o.run_id for o in offers} == {taken[0].run_id}
    assert [(t.message.message_id, t.message.text) for t in taken] == [(7, "Use the existing helper.")]
    assert taken[0].run_id.endswith(":run-1")


async def test_a_message_its_run_never_took_is_logged_as_for_a_run_that_ended(env, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger="temporalio.workflow")
    offers, taken = await _message_while_the_sandbox_starts(env, "msg-ended", answers=False)

    assert offers and taken == []
    said = [r for r in caplog.records if r.name == "temporalio.workflow" and "operator message 7" in r.getMessage()]
    assert "the run has ended" in said[-1].getMessage()
    assert all(r.levelname == "INFO" for r in said), "a message for a run that ended is no problem"


async def test_parallel_attempts_wait_for_the_operators_pick_and_publish_it(env):  # noqa: F811 - the fixture
    from temporalio.activity import _Definition

    from meta_harness.run_service.shared import OperatorMessage, PublishRequest, RouteRequest, RouteResult

    from .test_review_loop import AUTHOR, REVIEWER_B

    script = Script(verdicts=[CLEAN])
    published: list[PublishRequest] = []
    statuses: list[str] = []
    activities = [*script.activities(), *_task_activities(True, "")]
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

    @activity.defn(name="publish")
    async def publish(request: PublishRequest):
        published.append(request)
        return await by_name["publish"](request)

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request.reason)
        return request.status

    replaced = {"load_task", "route", "publish", "set_task_status"}
    workers = [a for a in activities if _Definition.from_callable(a).name not in replaced]
    workers += [load_task, route, publish, set_task_status]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=workers):
        handle = await env.client.start_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id="t-par"), id="run-task-t-par", task_queue=QUEUE
        )
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=9, text="2", when="choose"))
        result = await handle.result()
        history = await handle.fetch_history()

    assert [a.candidate for a in result.attempts[:2]] == [AUTHOR.label, REVIEWER_B.label]
    assert published[0].run_id.endswith(":run-2") and published[0].candidate == REVIEWER_B.label
    assert any("waiting for an operator to compare them" in s for s in statuses)
    path = HISTORIES / "patched-parallel-attempts.json"
    if os.environ.get("MH_RECORD_HISTORIES") and not path.exists():
        path.write_text(_public(history.to_json()))


async def test_a_sent_back_tasks_parallel_attempts_are_numbered_after_its_earlier_runs(env):  # noqa: F811
    """A task sent back with no pull request runs two attempts at once. Numbered from 1 again, they took its
    earlier run's id, and the run table and the event service kept the earlier run and dropped them."""
    from meta_harness.run_service.resume_activities import ResumeState
    from meta_harness.run_service.shared import Attempt, OperatorMessage, PublishRequest, RouteRequest, RouteResult

    from .test_review_loop import AUTHOR, REVIEWER_B

    script = Script(verdicts=[CLEAN])
    published: list[PublishRequest] = []
    statuses: list[TaskStatusRequest] = []
    recorded: list[str] = []
    activities = [*script.activities(), *_task_activities(True, "")]
    by_name = {_Definition.from_callable(a).name: a for a in activities}
    earlier = Attempt(1, "standard", AUTHOR.label, "run-task-t-back:run-1", "final", "it failed", "1.00")

    @activity.defn(name="load_task")
    async def load_task(task_id: str) -> TaskSpec:
        spec = await by_name["load_task"](task_id)
        spec.attempts, spec.retries = 2, 1
        return spec

    @activity.defn(name="resume_state")
    async def resume_state(task_id: str) -> ResumeState:
        return ResumeState(attempts=[earlier])

    @activity.defn(name="route")
    async def route(request: RouteRequest) -> RouteResult:
        result = await by_name["route"](request)
        result.candidates = [AUTHOR, REVIEWER_B]
        return result

    @activity.defn(name="publish")
    async def publish(request: PublishRequest):
        published.append(request)
        return await by_name["publish"](request)

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request)
        return request.status

    @activity.defn(name="record_attempt")
    async def record_attempt(record: AttemptRecord) -> None:
        recorded.append(record.attempt.run_id)

    replaced = {"load_task", "route", "publish", "set_task_status", "record_attempt"}
    workers = [a for a in activities if _Definition.from_callable(a).name not in replaced]
    workers += [load_task, resume_state, route, publish, set_task_status, record_attempt]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=workers):
        handle = await env.client.start_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id="t-back"), id="run-task-t-back", task_queue=QUEUE
        )
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=9, text="3", when="choose"))
        result = await handle.result()
        history = await handle.fetch_history()

    assert recorded[:2] == ["run-task-t-back:run-2", "run-task-t-back:run-3"]
    assert [a.attempt for a in result.attempts[:3]] == [1, 2, 3], "the earlier run stays first"
    assert published[0].run_id == "run-task-t-back:run-3" and published[0].candidate == REVIEWER_B.label
    waiting = next(s for s in statuses if s.reason_kind == "attempts_to_pick")
    assert waiting.reason_facts == {"count": 2, "attempts": [2, 3]}
    path = HISTORIES / "patched-parallel-runs-number-on.json"
    if os.environ.get("MH_RECORD_HISTORIES") and not path.exists():
        path.write_text(_public(history.to_json()))
