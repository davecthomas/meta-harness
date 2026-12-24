"""A parallel attempt whose activity fails for good ends its task, and every run beside it is still recorded.

The first attempt has finished or goes on, and the last one's prompt cannot be recorded, which fails it before its run
starts. The runs beside it are stopped and recorded once each, with what they spent, before the task fails.
"""

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowFailureError, WorkflowHandle
from temporalio.exceptions import ActivityError, ApplicationError, CancelledError
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from meta_harness.run_service import workflows
from meta_harness.run_service.prompt_activities import RunPromptRecord
from meta_harness.run_service.shared import (
    CANCELED_WITH_ATTEMPTS,
    AttemptRecord,
    CleanupResult,
    HarnessRequest,
    HarnessResult,
    OperatorMessage,
    RouteRequest,
    RouteResult,
    RunTaskInput,
    SlotRequest,
    TaskStatusRequest,
)
from meta_harness.run_service.workflows import RunTask

from .test_ended_run_record import LOST, Task, _back
from .test_replay import HISTORIES, _public
from .test_review_loop import AUTHOR, QUEUE, REVIEWER_A, REVIEWER_B, Script, env  # noqa: F401 - env is a fixture
from .waits import beating, until


def _took_in(events: list, kind: int) -> bool:
    """Whether the workflow has gone on from its last event of this kind."""
    came = [e.event_id for e in events if e.event_type == kind]
    took = [e.event_id for e in events if e.event_type == EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED]
    return bool(came and took and took[-1] > came[-1])


def _asked_to_cancel(events: list) -> bool:
    return _took_in(events, EventType.EVENT_TYPE_WORKFLOW_EXECUTION_CANCEL_REQUESTED)


def _failed(events: list) -> bool:
    """Whether the workflow knows that an attempt failed for good."""
    return _took_in(events, EventType.EVENT_TYPE_ACTIVITY_TASK_FAILED)


@dataclass
class Failing(Task):
    """A task of three attempts, the last of which fails for good at a chosen moment."""

    attempts: int = 3
    # The run that ends by itself as it is told to stop, on the next end that `ends` has for it.
    ends_as_stopped: str = ""
    fails: asyncio.Event = field(default_factory=asyncio.Event)
    # Set once a cleanup is asked for, and once it may answer. None: each answers at once.
    cleaning: asyncio.Event = field(default_factory=asyncio.Event)
    cleaned: asyncio.Event | None = None
    records: list[AttemptRecord] = field(default_factory=list)
    # The runs whose record is refused for good.
    refused: tuple[str, ...] = ()
    # Stand-ins of the test's own, in place of those of the same name.
    extra: list[Callable] = field(default_factory=list)

    def activities(self) -> list:
        by_name = {_Definition.from_callable(a).name: a for a in super().activities()}

        @activity.defn(name="route")
        async def route(request: RouteRequest) -> RouteResult:
            result = await by_name["route"](request)
            result.candidates = [AUTHOR, REVIEWER_A, REVIEWER_B]
            return result

        @activity.defn(name="record_prompt")
        async def record_prompt(record: RunPromptRecord) -> None:
            if record.run_id.endswith(":run-3"):
                await beating(self.fails, 60)
                raise ApplicationError("the event service refused the prompt", type="Refused", non_retryable=True)

        @activity.defn(name="run_harness")
        async def run_harness(request: HarnessRequest) -> HarnessResult:
            try:
                return await by_name["run_harness"](request)
            except asyncio.CancelledError:
                if not request.run_id.endswith(self.ends_as_stopped or "none"):
                    raise
                return await by_name["run_harness"](request)

        @activity.defn(name="cleanup_run")
        async def cleanup_run(run_id: str, grant: str = "") -> CleanupResult:
            self.cleaning.set()
            if self.cleaned is not None:
                await self.cleaned.wait()
            return await by_name["cleanup_run"](run_id, grant)

        @activity.defn(name="record_attempt")
        async def record_attempt(record: AttemptRecord) -> None:
            self.records.append(record)
            if record.attempt.run_id.endswith(self.refused or ("none",)):
                raise ApplicationError("the event service refused the record", type="Refused", non_retryable=True)
            await by_name["record_attempt"](record)

        own = [route, record_prompt, run_harness, cleanup_run, record_attempt, *self.extra]
        names = {_Definition.from_callable(a).name for a in own}
        return [*(a for name, a in by_name.items() if name not in names), *own]

    async def fail(
        self,
        env,  # noqa: F811 - the fixture
        when: Callable[[list], bool],
        record: str = "",
        cancel: bool = False,
        first: Callable[[WorkflowHandle], Awaitable[None]] | None = None,
        **worker: object,
    ) -> BaseException | None:
        """Runs the task, fails its last attempt once `when` says so of its history, and returns what the workflow
        failed with. cancel: the task is canceled too, once the first run stopped for that is being cleaned up. first:
        what happens to the task before that failure, which leaves a run in its cleanup until the failure is known."""
        async with Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[RunTask],
            activities=self.activities(),
            max_heartbeat_throttle_interval=timedelta(milliseconds=50),
            **worker,
        ):
            handle = await env.client.start_workflow(
                RunTask.run,
                RunTaskInput(task="", repo="", task_id="t-ended"),
                id=f"run-task-{record or uuid.uuid4().hex[:8]}",
                task_queue=QUEUE,
            )

            async def so() -> bool:
                return when((await handle.fetch_history()).events)

            async def told() -> bool:
                return _asked_to_cancel((await handle.fetch_history()).events)

            async def failed() -> bool:
                return _failed((await handle.fetch_history()).events)

            try:
                await until(so, "where its last attempt fails")
                if first is not None:
                    await first(handle)
                self.fails.set()
                if first is not None:
                    await until(failed, "the failure of its last attempt")
                    self.cleaned.set()
                if cancel:
                    await asyncio.wait_for(self.cleaning.wait(), 30)
                    await handle.cancel()
                    await until(told, "its cancel")
                    self.cleaned.set()
                with pytest.raises(WorkflowFailureError) as failure:
                    await handle.result()
            finally:
                self.over.set()
            history = await handle.fetch_history()
        path = HISTORIES / f"{record}.json"
        if record and os.environ.get("MH_RECORD_HISTORIES") and not path.exists():
            path.write_text(_public(history.to_json()))
        return failure.value.cause

    def beside(self, events: list) -> bool:
        """Whether one attempt's result is back with the workflow and another's run goes on, or its cleanup does."""
        return self.there.is_set() and _back(events)

    def recorded(self) -> list[str]:
        return sorted(r.attempt.run_id.rsplit(":", 1)[1] for r in self.records)


async def test_a_failed_attempt_stops_and_records_the_ones_beside_it(env):  # noqa: F811 - the fixture
    """The first attempt finished, the second goes on until it is stopped, and the third fails before its run."""
    task = Failing(Script(), ends={"run-2": [""]}, cleanups=["0.70"])

    failure = await task.fail(env, task.beside, record="patched-failure-meets-parallel")

    assert task.told() == {"run-1": ("completed", Decimal("1.00")), "run-2": ("", Decimal("0.70"))}
    assert task.recorded() == ["run-1", "run-2"], "once each, and nothing for an attempt with no run"
    assert task.stored["run-2"].attempt.detail == CANCELED_WITH_ATTEMPTS
    assert isinstance(failure, ActivityError) and "refused the prompt" in str(failure.cause), "the first failure"
    assert task.statuses == ["running", "failed"]
    assert sorted(task.started) == ["run-1", "run-2"]


@pytest.mark.parametrize("end", ("completed", "harness_error"))
async def test_a_run_that_ends_by_itself_as_it_is_stopped_is_recorded(env, end: str):  # noqa: F811 - the fixture
    """Its result comes back in place of the stop. One on Muxxy's side would otherwise take the run up again."""
    task = Failing(Script(), ends={"run-2": ["", end]}, cleanups=[None], ends_as_stopped="run-2")

    await task.fail(env, task.beside)

    assert task.told() == {"run-1": ("completed", Decimal("1.00")), "run-2": (end, Decimal("1.00"))}
    assert task.recorded() == ["run-1", "run-2"] and task.statuses == ["running", "failed"]


async def test_a_run_stopped_in_its_wait_to_be_taken_up_again_is_recorded(env):  # noqa: F811 - the fixture
    task = Failing(Script(), ends={"run-1": ["harness_error"], "run-2": ["harness_error"]}, cleanups=["0.70", "0.80"])

    await task.fail(env, lambda events: sum(e.event_type == EventType.EVENT_TYPE_TIMER_STARTED for e in events) == 2)

    assert {run: end for run, (end, _) in task.told().items()} == {"run-1": "harness_error", "run-2": "harness_error"}
    assert task.recorded() == ["run-1", "run-2"] and sorted(task.started) == ["run-1", "run-2"]


async def test_a_run_stopped_in_its_cleanup_is_recorded(env):  # noqa: F811 - the fixture
    task = Failing(Script(), held="cleanup_run", ends={"run-2": [LOST]}, cleanups=["0.70"])

    await task.fail(env, task.beside)

    assert task.told() == {"run-1": ("completed", Decimal("1.00")), "run-2": (LOST, Decimal("0.70"))}
    assert task.recorded() == ["run-1", "run-2"]


async def test_a_cancel_as_the_attempts_are_stopped_leaves_no_run_out(env):  # noqa: F811 - the fixture
    task = Failing(Script(), ends={"run-2": [""]}, cleanups=["0.70"], cleaned=asyncio.Event())

    failure = await task.fail(env, task.beside, cancel=True)

    assert task.told() == {"run-1": ("completed", Decimal("1.00")), "run-2": ("", Decimal("0.70"))}
    assert task.recorded() == ["run-1", "run-2"]
    assert isinstance(failure, CancelledError) and task.statuses == ["running", "canceled"]


async def test_a_record_that_is_refused_for_good_leaves_the_other_attempts_recorded(env):  # noqa: F811 - the fixture
    task = Failing(Script(), attempts=2, refused=("run-1",))

    failure = await task.fail(env, lambda events: True)

    assert task.recorded() == ["run-1", "run-2"] and task.told() == {"run-2": ("completed", Decimal("1.00"))}
    assert isinstance(failure, ActivityError) and "refused the record" in str(failure.cause)


async def test_a_run_that_is_being_recorded_is_not_cut_short(env, monkeypatch):  # noqa: F811 - the fixture
    """The run waited for a slot to be started again, its goal paused, and its task could not say so. It was stopped and
    was being closed for that as another attempt failed."""
    task = Failing(Script(), ends={"run-1": ["harness_error"], "run-2": [""]}, cleanups=["1.20", "1.20"])
    task.cleaned = asyncio.Event()
    asked: list[str] = []

    @activity.defn(name="ask_run_slot")
    async def ask_run_slot(request: SlotRequest) -> bool:
        asked.append(request.run_id)
        return asked.count(request.run_id) == 1

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        if request.reason_kind == "paused_with_goal":
            raise ApplicationError("the task service refused the status", type="Refused", non_retryable=True)
        return request.status

    task.extra = [ask_run_slot, set_task_status]

    async def pause(handle: WorkflowHandle) -> None:
        await until(lambda: len(asked) > 3, "the run's wait for a slot")
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="", when="pause"))
        await asyncio.wait_for(task.cleaning.wait(), 30)

    # The activities that go on meanwhile keep the server's clock from skipping the wait before a run is started again.
    monkeypatch.setattr(workflows, "WORKER_RESTART_WAIT", timedelta(milliseconds=50))
    # The wait for a slot asks again and again, so its history never rests. `pause` waits until it asks.
    await task.fail(env, lambda _: task.there.is_set(), first=pause, workflow_runner=UnsandboxedWorkflowRunner())

    assert task.told() == {"run-1": ("harness_error", Decimal("1.20")), "run-2": ("", Decimal("1.20"))}
    assert task.recorded() == ["run-1", "run-2"]
