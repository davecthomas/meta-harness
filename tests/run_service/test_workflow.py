"""The RunTask workflow's run loop, against stand-in activities on Temporal's time-skipping test server.

Each test scripts how each candidate's run ends and checks the Decide step:
a finished run ends the loop, a failure on Muxxy's side takes the same run up
again, the model provider's failure moves to the next candidate, a limit ends
the task, and a used-up tier escalates once.
"""

import ast
import asyncio
import contextlib
import json
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.api.enums.v1 import EventType
from temporalio.exceptions import ApplicationError
from temporalio.client import WorkflowFailureError, WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from meta_harness import db, outside, remote, said, user_keys
from meta_harness.code_hosts import GrantMissing
from meta_harness.planner import client as planner_client
from meta_harness.run_service import activities, run_grants, workflows
from meta_harness.run_service.shared import (
    AttemptRecord,
    Candidate,
    CleanupResult,
    HarnessRequest,
    HarnessResult,
    PreparedRun,
    RouteRecord,
    RouteRequest,
    RouteResult,
    RunTaskInput,
    StatusReceipt,
    TaskSpec,
    TaskStatusRequest,
)
from meta_harness.run_service.errors_interceptor import ErrorsInterceptor
from meta_harness.run_service.prompt_activities import RunPromptRecord
from meta_harness.run_service.workflows import HARNESS_GRACE, WORKER_RESTARTS, RunTask
from meta_harness.supervisor import failures

from . import waits
from .test_replay import free_slots

QUEUE = "test-run-task"


def _candidate(tier: str, index: int, minutes: int) -> Candidate:
    return Candidate(
        label=f"harness:pi-{tier}/claude:m{index}",
        profile_name=f"pi-{tier}",
        engine="claude",
        model=f"m{index}",
        profile={"name": f"pi-{tier}", "tools": ["read"], "max_turns": 10, "max_minutes": minutes, "image": "x"},
    )


TIERS = {
    "standard": [_candidate("standard", 0, 45), _candidate("standard", 1, 45)],
    "complex": [_candidate("complex", 0, 120)],
}
THINKING = {"standard": "medium", "complex": "high"}


@dataclass
class Script:
    """How each run ends, by candidate label, and what the stand-in activities saw."""

    ends: dict[str, tuple[str, str]]
    # The pairs a pinned task tries, in order; none for a task the router places.
    pinned: list[Candidate] = field(default_factory=list)
    # Candidates whose run is stopped because a service it was given died, by label.
    service_lost: set[str] = field(default_factory=set)
    # How each candidate's next tries fail on Muxxy's side before its run ends as `ends` says, by label: the type
    # of the error the activity ends with. One is used up by each try.
    down: dict[str, list[str]] = field(default_factory=dict)
    # What cleanup_run reads off a run's grant: None for a cost no one learned.
    cleanup_cost: str | None = "0"
    routes: list[RouteRequest] = field(default_factory=list)
    runs: list[tuple[HarnessRequest, float]] = field(default_factory=list)
    statuses: list[TaskStatusRequest] = field(default_factory=list)
    # The runs cleanup_run stopped, in order.
    cleaned: list[str] = field(default_factory=list)
    # The record of each run, in order.
    recorded: list[AttemptRecord] = field(default_factory=list)

    def activities(self):
        @activity.defn(name="prepare")
        async def prepare(request: RunTaskInput) -> PreparedRun:
            first, *more = self.pinned or [None]
            return PreparedRun(template="inline", prompt=request.task, pinned=first, pinned_more=more)

        @activity.defn(name="route")
        async def route(request: RouteRequest) -> RouteResult:
            self.routes.append(request)
            tier = request.floor or "standard"
            return RouteResult(
                tier=tier,
                method="floor" if request.floor else "classifier",
                confidence=0.9,
                candidates=TIERS[tier],
                tiers=["standard", "complex"],
                on_exhausted="escalate",
                classifier_usd="0",
                config_id="c",
                thinking=THINKING[tier],
            )

        @activity.defn(name="run_harness")
        async def run_harness(request: HarnessRequest) -> HarnessResult:
            self.runs.append((request, activity.info().start_to_close_timeout.total_seconds()))
            if request.candidate.label in self.service_lost:
                raise ApplicationError(
                    "the run was stopped because its database was stopped for using more memory than it is allowed",
                    type="ServiceLost",
                    non_retryable=True,
                )
            failing = self.down.get(request.candidate.label) or []
            if failing:
                how = failing.pop(0)
                # Non-retryable, so each is one take-up of the workflow's, not one of Temporal's tries.
                raise ApplicationError(f"{how}: no answer", type=how, non_retryable=True)
            status, end_reason = self.ends[request.candidate.label]
            return HarnessResult(
                attempt=1,
                run_id=request.run_id,
                status=status,
                end_reason=end_reason,
                reattached=False,
                turns=3,
                failed_calls=0,
                tokens_in=10,
                tokens_out=5,
                usd=1.0,
                files_changed=[],
                answer="done",
                spend_limit_usd=request.spend_limit_usd,
                grant_spent_usd="1.00",
            )

        @activity.defn(name="cleanup_run")
        async def cleanup_run(run_id: str) -> CleanupResult:
            self.cleaned.append(run_id)
            return CleanupResult(grant_spent_usd=self.cleanup_cost)

        return [prepare, route, run_harness, cleanup_run]

    def task_activities(self):
        """Stand-ins for the task service and the record activities, which a Task API task runs."""

        @activity.defn(name="load_task")
        async def load_task(task_id: str) -> TaskSpec:
            return TaskSpec(
                task_id=task_id,
                status="queued",
                repo="",
                title="Fix the bug",
                description="Fix the bug.",
                checks=[],
                pin="",
                floor="",
                ceiling="",
                spend_limit_usd="10.00",
                closes="",
            )

        @activity.defn(name="set_task_status")
        async def set_task_status(request: TaskStatusRequest) -> StatusReceipt:
            self.statuses.append(request)
            return StatusReceipt(0, 40 + len(self.statuses))

        @activity.defn(name="record_route")
        async def record_route(record: RouteRecord) -> None:
            return None

        @activity.defn(name="record_attempt")
        async def record_attempt(record: AttemptRecord) -> None:
            self.recorded.append(record)

        @activity.defn(name="record_prompt")
        async def record_prompt(record: RunPromptRecord) -> None:
            return None

        return [*free_slots(), load_task, set_task_status, record_route, record_attempt, record_prompt]


@pytest.fixture
async def env():
    try:
        environment = await WorkflowEnvironment.start_time_skipping()
    except Exception as err:  # noqa: BLE001 - the test server is a download; without it these tests cannot run
        pytest.skip(f"Temporal's time-skipping test server is not available: {err}")
    async with environment:
        yield environment


async def _run(env: WorkflowEnvironment, script: Script, spend: str = "10.00", **more):
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=script.activities()):
        return await env.client.execute_workflow(
            RunTask.run,
            RunTaskInput(task="Fix the bug.", spend_limit_usd=spend, **more),
            id=f"run-task-test-{uuid.uuid4().hex[:8]}",
            task_queue=QUEUE,
        )


async def test_a_finished_run_ends_the_loop_with_the_tier_thinking_and_the_profile_timeout(env):
    script = Script(ends={TIERS["standard"][0].label: ("FINISHED", "completed")})

    result = await _run(env, script)

    assert [a.decision for a in result.attempts] == ["finished"]
    request, timeout_seconds = script.runs[0]
    assert request.thinking == "medium"
    assert timeout_seconds == 45 * 60 + HARNESS_GRACE.total_seconds()


async def test_the_model_providers_failure_moves_to_the_next_candidate_with_what_is_left(env):
    script = Script(
        ends={
            TIERS["standard"][0].label: ("ERROR", "model_error"),
            TIERS["standard"][1].label: ("FINISHED", "completed"),
        }
    )

    result = await _run(env, script, spend="5.00")

    assert [a.decision for a in result.attempts] == ["next_candidate", "finished"]
    assert [r.spend_limit_usd for r, _ in script.runs] == ["5.00", "4.00"]
    assert result.spent_usd == "2.00"


async def test_a_pinned_task_tries_its_next_model_when_the_first_cannot_go_on(env):
    first, second = _candidate("plan", 0, 30), _candidate("plan", 1, 30)
    script = Script(
        ends={first.label: ("ERROR", "model_error"), second.label: ("FINISHED", "completed")},
        pinned=[first, second],
    )

    result = await _run(env, script)

    assert [a.decision for a in result.attempts] == ["next_candidate", "finished"]
    assert [r.candidate.label for r, _ in script.runs] == [first.label, second.label]
    assert script.routes == [], "a pinned task is never routed"


async def test_a_pinned_task_with_one_model_fails_when_it_cannot_go_on(env):
    only = _candidate("plan", 0, 30)
    script = Script(ends={only.label: ("ERROR", "model_error")}, pinned=[only])

    with pytest.raises(WorkflowFailureError) as failure:
        await _run(env, script)

    assert "every candidate failed" in str(failure.value.cause)
    assert len(script.runs) == 1


async def test_a_run_that_lost_a_service_is_not_run_again_as_it_is_and_the_next_model_starts_fresh(env):
    first, second = TIERS["standard"]
    script = Script(ends={second.label: ("FINISHED", "completed")}, service_lost={first.label})

    result = await _run(env, script)

    assert [a.decision for a in result.attempts] == ["next_candidate", "finished"]
    assert "its database was stopped" in result.attempts[0].detail
    # One run each: the lost one is not retried on the same sandbox.
    assert [r.candidate.label for r, _ in script.runs] == [first.label, second.label]


async def test_a_run_that_ends_on_a_limit_ends_the_task(env):
    script = Script(ends={TIERS["standard"][0].label: ("ERROR", "max_turns")})

    with pytest.raises(WorkflowFailureError) as failure:
        await _run(env, script)

    assert "ended for good" in str(failure.value.cause)
    assert len(script.runs) == 1


@pytest.mark.parametrize(
    ("step", "kind"), [("prepare", "run_error"), ("run_harness", "run_ended_for_good")], ids=["prepare", "run_harness"]
)
async def test_a_stop_says_which_permission_the_github_app_lacked(env, step, kind):
    """So the task goes on once the App holds that one (supervisor/loop.py _app_back)."""
    script = Script(ends={})

    @activity.defn(name=step)
    async def lacks_one(_: Any) -> None:
        raise GrantMissing("Resource not accessible by integration", {"workflows": "write"})

    others = [
        each
        for each in (*script.activities(), *script.task_activities())
        if _Definition.from_callable(each).name != step
    ]
    queue, interceptors = f"test-lacks-{uuid.uuid4().hex[:8]}", [ErrorsInterceptor()]
    async with Worker(
        env.client, task_queue=queue, workflows=[RunTask], activities=[*others, lacks_one], interceptors=interceptors
    ):
        with pytest.raises(WorkflowFailureError):
            await env.client.execute_workflow(
                RunTask.run, RunTaskInput(task="", task_id="t-lacks"), id=queue, task_queue=queue
            )

    end = script.statuses[-1]
    assert (end.status, end.reason_kind, end.reason_facts["cause"]) == ("failed", kind, "GrantMissing")
    assert end.reason_facts["permissions"] == {"workflows": "write"}
    assert "_health_failure" not in end.reason_facts
    assert end.attempt == 0 and end.status_revision == 39 + len(script.statuses)
    assert end.health_failure["cause"] == "GrantMissing"
    assert end.health_failure["final_attempt"] == 1
    assert end.health_failure["scoped_key"].startswith("worker:")
    assert uuid.UUID(end.health_failure["failure_id"])


async def test_a_used_up_tier_escalates_once_with_the_higher_tier_thinking_and_timeout(env):
    script = Script(
        ends={
            TIERS["standard"][0].label: ("ERROR", "model_error"),
            TIERS["standard"][1].label: ("ERROR", "model_error"),
            TIERS["complex"][0].label: ("FINISHED", "completed"),
        }
    )

    result = await _run(env, script)

    assert [r.floor for r in script.routes] == ["", "complex"]
    assert [a.tier for a in result.attempts] == ["standard", "standard", "complex"]
    request, timeout_seconds = script.runs[-1]
    assert request.thinking == "high"
    assert timeout_seconds == 120 * 60 + HARNESS_GRACE.total_seconds()


async def test_the_top_tier_used_up_fails_the_task(env):
    script = Script(
        ends={
            TIERS["standard"][0].label: ("ERROR", "model_error"),
            TIERS["standard"][1].label: ("ERROR", "model_error"),
            TIERS["complex"][0].label: ("ERROR", "model_error"),
        }
    )

    with pytest.raises(WorkflowFailureError) as failure:
        await _run(env, script)

    assert "every candidate failed (3 runs)" in str(failure.value.cause)


async def _run_task(env: WorkflowEnvironment, script: Script):
    """Runs a Task API task, as every deployed RunTask is, which writes its statuses (script.statuses)."""
    activities = [*script.activities(), *script.task_activities()]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities):
        return await env.client.execute_workflow(
            RunTask.run,
            RunTaskInput(task="", task_id="t-1"),
            id=f"run-task-test-{uuid.uuid4().hex[:8]}",
            task_queue=QUEUE,
        )


async def test_a_run_whose_tries_all_time_out_is_taken_up_again_on_the_same_model(env):
    """A lost heartbeat is Muxxy's side: the same run is taken up again by its run id, on its model, and no
    second candidate starts. The workflow reads a timed-out activity as the cause TimeoutError, which the stand-in
    ends with: the test server does not skip time while an activity runs, so a real heartbeat timeout would take
    ten seconds a try."""
    first, second = TIERS["standard"]
    script = Script(ends={second.label: ("FINISHED", "completed")}, down={first.label: ["TimeoutError"] * 100})

    with pytest.raises(WorkflowFailureError) as failure:
        await _run(env, script)

    assert "stopped on Muxxy's side" in str(failure.value.cause) and "TimeoutError" in str(failure.value.cause)
    assert {r.candidate.label for r, _ in script.runs} == {first.label}, "no second candidate starts"
    assert {r.run_id for r, _ in script.runs} == {script.runs[0][0].run_id}, "the same run each time"
    assert len(script.runs) == 1 + WORKER_RESTARTS


@pytest.mark.parametrize("cause", ["SandboxUnavailable", "HarnessUnavailable", "GatewayUnavailable"])
async def test_a_system_that_did_not_answer_keeps_the_run_and_its_model(env, cause: str):
    first, second = TIERS["standard"]
    script = Script(
        ends={first.label: ("FINISHED", "completed"), second.label: ("FINISHED", "completed")},
        down={first.label: [cause, cause]},
    )

    result = await _run(env, script)

    assert [a.decision for a in result.attempts] == ["finished"], "one attempt: the run was kept"
    assert [r.candidate.label for r, _ in script.runs] == [first.label] * 3
    assert {r.run_id for r, _ in script.runs} == {script.runs[0][0].run_id}


async def test_a_run_the_harness_ended_on_its_own_error_is_taken_up_again_and_not_moved_on(env):
    first, second = TIERS["standard"]
    script = Script(ends={first.label: ("ERROR", "harness_error"), second.label: ("FINISHED", "completed")})

    with pytest.raises(WorkflowFailureError):
        await _run(env, script)

    assert [r.candidate.label for r, _ in script.runs] == [first.label] * (1 + WORKER_RESTARTS)


@pytest.mark.parametrize("cause", ["HarnessUnavailable", "WorkerShutdown"])
async def test_after_the_waits_the_task_goes_back_to_the_queue_failing_outside_it_and_names_the_cause(env, cause):
    first = TIERS["standard"][0]
    script = Script(ends={first.label: ("FINISHED", "completed")}, down={first.label: [cause] * 100})

    with pytest.raises(WorkflowFailureError):
        await _run_task(env, script)

    failed = script.statuses[-1]
    assert (failed.status, failed.reason_kind) == ("failed", "run_system_down")
    assert failed.reason_facts == {"run": 1, "cause": cause}
    task = {
        "id": "t-1",
        "status": "failed",
        "status_reason": failed.reason,
        "reason_kind": failed.reason_kind,
        "reason_facts": failed.reason_facts,
    }
    read = failures.of(task)
    assert (read.kind, read.cause, read.diagnosis) == (failures.TRANSIENT, cause, "infrastructure")
    assert said.failure(task) == said.stopped("infrastructure"), "the outcome names the cause, never 'could not tell'"
    assert len(script.runs) == 1 + WORKER_RESTARTS


def _held(script: Script) -> tuple[list, asyncio.Event, asyncio.Event]:
    """The script's activities, with each run held until release is set: reached is set once a run starts, so a
    test acts while the run is in progress and then lets it end as the script says."""
    reached, release = asyncio.Event(), asyncio.Event()
    activities = [*script.activities(), *script.task_activities()]
    runs = next(a for a in activities if _Definition.from_callable(a).name == "run_harness")

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest) -> HarnessResult:
        reached.set()
        await release.wait()
        return await runs(request)

    others = [a for a in activities if _Definition.from_callable(a).name != "run_harness"]
    return [*others, run_harness], reached, release


async def _start_task(env: WorkflowEnvironment) -> WorkflowHandle:
    return await env.client.start_workflow(
        RunTask.run,
        RunTaskInput(task="", task_id="t-1"),
        id=f"run-task-test-{uuid.uuid4().hex[:8]}",
        task_queue=QUEUE,
    )


def _canceled_once(script: Script) -> None:
    """The run was stopped and counted once, and its task ended canceled."""
    assert len(script.runs) == 1, "canceled before the run was taken up again"
    assert script.cleaned == [script.runs[0][0].run_id]
    assert script.statuses[-1].status == "canceled"


async def test_a_cancel_while_the_run_waits_to_be_taken_up_again_stops_it(env):
    """A run that lost its worker may still be going in its sandbox: a cancel in the wait stops it and counts its
    cost, as a cancel during the run does."""
    first = TIERS["standard"][0]
    script = Script(ends={first.label: ("FINISHED", "completed")}, down={first.label: ["HarnessUnavailable"] * 100})
    activities = [*script.activities(), *script.task_activities()]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities):
        handle = await _start_task(env)
        # The wait before the run is taken up again.
        await waits.reached(handle, EventType.EVENT_TYPE_TIMER_STARTED)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await handle.result()

    _canceled_once(script)
    assert [r.ended_on for r in script.recorded] == ["HarnessUnavailable"], "its record says what it ended on"


async def test_a_cancel_that_comes_with_the_runs_failure_stops_it(env):
    """The cancel and run_harness's failure reach the workflow in one workflow task, and the SDK raises the cancel
    bare in place of the failure: the run, which may still be going in its sandbox, is stopped and counted all the
    same."""
    first = TIERS["standard"][0]
    script = Script(ends={first.label: ("FINISHED", "completed")}, down={first.label: ["HarnessUnavailable"] * 100})
    activities, reached, release = _held(script)
    async with Worker(env.client, task_queue=QUEUE, activities=activities):
        # With no cache the worker keeps no sticky queue, so the workflow's next task goes to the worker after it.
        async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], max_cached_workflows=0):
            handle = await _start_task(env)
            await asyncio.wait_for(reached.wait(), timeout=30)
        # With no worker for the workflow, the run's failure and the cancel wait for its next workflow task together.
        release.set()
        await waits.reached(handle, EventType.EVENT_TYPE_ACTIVITY_TASK_FAILED)
        await handle.cancel()
        async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask]):
            with pytest.raises(WorkflowFailureError):
                await handle.result()

    _canceled_once(script)


@pytest.mark.parametrize("ends", ["failed", "finished"])
async def test_a_cancel_the_run_took_as_it_ended_on_its_own_stops_it(env, ends):
    """The cancel comes while run_harness runs, and the SDK hands it to the activity, which ends on its own all the
    same: with a failure that would take the run up again, or finished, which would publish the work of a canceled
    task. The run is stopped and counted, and the task ends canceled."""
    first = TIERS["standard"][0]
    down = {first.label: ["HarnessUnavailable"] * 100} if ends == "failed" else {}
    script = Script(ends={first.label: ("FINISHED", "completed")}, down=down)
    activities, reached, release = _held(script)
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities):
        handle = await _start_task(env)
        await asyncio.wait_for(reached.wait(), timeout=30)
        await handle.cancel()
        await waits.reached(handle, EventType.EVENT_TYPE_ACTIVITY_TASK_CANCEL_REQUESTED)
        release.set()
        with pytest.raises(WorkflowFailureError):
            await handle.result()

    _canceled_once(script)


async def test_a_failure_on_the_models_side_still_moves_on_and_one_on_its_own_work_ends_the_run(env):
    """Only Muxxy's side is taken up again: the provider's failure tries the next candidate, as before, and the
    work's own failure (a limit) is final at once."""
    first, second = TIERS["standard"]
    moved = Script(ends={first.label: ("ERROR", "model_error"), second.label: ("FINISHED", "completed")})
    ended = Script(ends={first.label: ("ERROR", "max_turns"), second.label: ("FINISHED", "completed")})

    result = await _run(env, moved)
    with pytest.raises(WorkflowFailureError) as failure:
        await _run(env, ended)

    assert [r.candidate.label for r, _ in moved.runs] == [first.label, second.label]
    assert [a.decision for a in result.attempts] == ["next_candidate", "finished"]
    assert "ended for good" in str(failure.value.cause) and len(ended.runs) == 1


async def test_a_candidate_whose_image_is_missing_moves_on_at_once(env):
    """Images are built on the machine and never pulled: taking the same run up again starts the same missing
    image, while the next candidate's profile may name one the machine has."""
    first, second = TIERS["standard"]
    script = Script(
        ends={first.label: ("FINISHED", "completed"), second.label: ("FINISHED", "completed")},
        down={first.label: ["ImageMissing"]},
    )

    result = await _run(env, script)

    assert [r.candidate.label for r, _ in script.runs] == [first.label, second.label]
    assert [a.decision for a in result.attempts] == ["next_candidate", "finished"]


def test_the_workflow_keeps_no_cause_list_of_its_own():
    """Which failure is whose is failures.py's to say (of_run): a module-level set, tuple or list of error types or
    end reasons in workflows.py is a second answer that drifts from it."""
    tree = ast.parse(Path(workflows.__file__).read_text())
    causes = set(failures.CAUSES) | {"TimeoutError", "WorkerShutdown"}
    for node in tree.body:
        if not isinstance(node, ast.Assign | ast.AnnAssign) or node.value is None:
            continue
        value = node.value
        if isinstance(value, ast.Call) and getattr(value.func, "id", "") in ("frozenset", "set", "tuple", "list"):
            value = value.args[0] if value.args else value
        if isinstance(value, ast.Set | ast.Tuple | ast.List):
            named = {e.value for e in value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
            assert not named & causes, f"line {node.lineno}: a cause list failures.py does not own: {named & causes}"


@pytest.mark.parametrize(
    ("kind", "words"),
    [(None, "the planning run finished"), ("document_review", "the review run finished")],
)
async def test_a_planning_task_and_a_review_task_each_say_what_their_run_did(env, kind, words):
    script = Script(ends={TIERS["standard"][0].label: ("FINISHED", "completed")})

    result = await _run(env, script, task_type="plan", task_kind=kind)

    assert result.outcome_reason.startswith(words)


@contextlib.contextmanager
def memory_cost_store(rows: dict[str, Decimal | None]):
    """Track run costs in memory for tests without Postgres."""

    class Cursor:
        def __init__(self, row: tuple[Decimal | None] | None = None) -> None:
            self._row = row

        def fetchone(self) -> tuple[Decimal | None] | None:
            return self._row

    class Connection:
        def execute(self, sql: str, params: tuple = ()) -> Cursor:
            if sql.startswith("SELECT"):
                run_id = params[0]
                return Cursor((rows[run_id],) if run_id in rows else None)
            if sql.startswith("DELETE"):
                run_id = params[0]
                if run_id in rows and rows[run_id] is None:
                    del rows[run_id]
                return Cursor()
            if sql.startswith("INSERT"):
                run_id = params[0]
                spent = params[1] if len(params) > 1 else None
                if run_id not in rows:
                    rows[run_id] = spent
                elif spent is not None and (rows[run_id] is None or spent > rows[run_id]):
                    rows[run_id] = spent
                return Cursor()
            raise AssertionError(f"unexpected SQL in memory_cost_store: {sql}")

    yield Connection()


async def test_pinned_planning_filters_to_owners_keys_and_424_fails_once_with_zero_spend(env, monkeypatch, tmp_path):
    pin = "harness:pi-plan/claude:claude-opus-5-5,harness:pi-plan/openai-responses:gpt-6-sol"
    monkeypatch.setenv(user_keys.SETTING, f"file:{tmp_path}")
    monkeypatch.setenv("MH_SERVICE_KEY", "svc")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    monkeypatch.setenv("MH_CONFIG_SOURCE", "file")
    monkeypatch.setattr(activities, "_COSTS_HERE", {})

    rows: dict[str, Decimal | None] = {}
    monkeypatch.setattr(db, "session", lambda *args, **kwargs: memory_cost_store(rows))

    async def released(tag: str, run_id: str, ref: str) -> str:
        return ""

    monkeypatch.setattr(activities, "_release", released)

    gave_up: list[tuple[str, str]] = []
    monkeypatch.setattr(outside, "gave_up", lambda system, detail="": gave_up.append((system, detail)))

    providers = ["openai"]

    def fake_payer(self, task_id: str) -> dict:
        return {"owner": "ana@example.com", "profile_id": "u-ana", "models": {}, "providers": list(providers)}

    monkeypatch.setattr(planner_client.GoalsClient, "payer", fake_payer)

    grant_posts: list[tuple[str, str]] = []
    live_grants: dict[str, dict] = {}

    def gateway_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/run-grants":
            body = json.loads(request.content)
            grant_posts.append((body["engine"], body["model"]))
            if body["engine"] == "claude":
                return httpx.Response(
                    424, json={"detail": "Model profile 'u-ana' names no credential_ref for anthropic"}
                )
            grant = {
                "created": True,
                "grant_key": "rg_ok",
                "engine": body["engine"],
                "model": body["model"],
                "spend_limit_usd": body["spend_limit_usd"],
                "spent_usd": "0.15",
                "expires_at": "2026-12-22T00:00:00Z",
            }
            live_grants[body["run_id"]] = grant
            return httpx.Response(200, json=grant)
        run_id = request.url.path.rsplit("/", 1)[1]
        if request.method == "GET":
            grant = live_grants.get(run_id)
            return httpx.Response(200, json=grant) if grant else httpx.Response(404, json={"detail": "not found"})
        if request.method == "DELETE":
            grant = live_grants.pop(run_id, None)
            return httpx.Response(
                200, json={"revoked": grant is not None, "spent_usd": grant["spent_usd"] if grant else "0"}
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        run_grants,
        "_client",
        lambda: remote.connect("gateway", "http://gateway.test", transport=httpx.MockTransport(gateway_handler)),
    )

    recorded: list[AttemptRecord] = []
    statuses: list[TaskStatusRequest] = []

    @activity.defn(name="load_task")
    async def load_task(task_id: str) -> TaskSpec:
        return TaskSpec(
            task_id=task_id,
            status="queued",
            repo="",
            title="Plan: Test goal",
            description="Plan this goal.",
            checks=[],
            pin=pin,
            floor="",
            ceiling="",
            spend_limit_usd="4.00",
            closes="",
            task_type="plan",
        )

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest) -> HarnessResult:
        tag = f"[{request.run_id}]"
        try:
            await activities._issue_grant(tag, request, activity.info().workflow_id)
        except ApplicationError as err:
            if err.non_retryable:
                await activities._revoke_grant(tag, request.run_id)
            raise
        spent = await activities._revoke_grant(tag, request.run_id)
        return HarnessResult(
            attempt=1,
            run_id=request.run_id,
            status="FINISHED",
            end_reason="completed",
            reattached=False,
            turns=1,
            failed_calls=0,
            tokens_in=10,
            tokens_out=5,
            usd=0.15,
            files_changed=[],
            answer="Plan drafted.",
            answer_source="final_text",
            spend_limit_usd=request.spend_limit_usd,
            grant_spent_usd=spent,
        )

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request)
        return request.status

    @activity.defn(name="record_attempt")
    async def record_attempt(record: AttemptRecord) -> None:
        recorded.append(record)

    @activity.defn(name="record_prompt")
    async def record_prompt(record: RunPromptRecord) -> None:
        del record

    wf_activities = [
        load_task,
        activities.prepare,
        run_harness,
        activities.cleanup_run,
        set_task_status,
        record_attempt,
        record_prompt,
    ]
    queue = f"test-pinned-keys-{uuid.uuid4().hex[:8]}"
    async with Worker(env.client, task_queue=queue, workflows=[RunTask], activities=wf_activities):
        result = await env.client.execute_workflow(
            RunTask.run,
            RunTaskInput(task="", task_id="t-plan-openai"),
            id=f"run-task-openai-{uuid.uuid4().hex[:8]}",
            task_queue=queue,
        )

    assert result.outcome == "planned"
    assert [a.candidate for a in result.attempts] == ["harness:pi-plan/openai-responses:gpt-6-sol"]
    assert grant_posts == [("openai-responses", "gpt-6-sol")]
    assert gave_up == []

    # Mid-run key removal: prepare allows claude, then the gateway answers 424 at grant time.
    providers[:] = ["anthropic"]
    grant_posts.clear()
    recorded.clear()
    statuses.clear()
    gave_up.clear()
    rows.clear()
    activities._COSTS_HERE.clear()

    async with Worker(env.client, task_queue=queue, workflows=[RunTask], activities=wf_activities):
        with pytest.raises(WorkflowFailureError):
            await env.client.execute_workflow(
                RunTask.run,
                RunTaskInput(task="", task_id="t-plan-424"),
                id=f"run-task-424-{uuid.uuid4().hex[:8]}",
                task_queue=queue,
            )

    assert grant_posts == [("claude", "claude-opus-5-5")]
    assert [(r.attempt.attempt, r.attempt.decision, Decimal(r.attempt.spent_usd)) for r in recorded] == [
        (1, "final", Decimal("0"))
    ]
    assert gave_up == []
    end = statuses[-1]
    assert end.status == "failed" and end.reason_facts.get("cause") == "NoModelKey"
    read = failures.of(
        {
            "id": "t-plan-424",
            "status": end.status,
            "status_reason": end.reason,
            "reason_kind": end.reason_kind,
            "reason_facts": end.reason_facts,
        }
    )
    assert (read.permission, read.lift) == ("model_key", "add_model_key")
