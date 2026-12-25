"""A run that ended by itself is recorded once, with what it spent, whenever its task's cancel comes.

A cancel ends whatever the workflow waits for. Each test holds one step after a run ended, cancels the task there, and
reads what the store was given. The store here keeps the first record of a run id and drops the rest, as the run table
and the event service do.
"""

import asyncio
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

import pytest
from temporalio import activity, workflow
from temporalio.activity import _Definition
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from meta_harness.run_service.base_checks import BaseChecksRequest, BaseChecksResult
from meta_harness.run_service.resume_activities import ResumeState
from meta_harness.run_service.shared import (
    Attempt,
    AttemptRecord,
    CleanupResult,
    HarnessRequest,
    HarnessResult,
    RouteRequest,
    RouteResult,
    RunTaskInput,
    TaskSpec,
    TaskStatusRequest,
)
from meta_harness.run_service.workflows import RunTask

from .test_replay import HISTORIES, _public, _task_activities, stored_attempt
from .test_review_loop import AUTHOR, CLEAN, QUEUE, REVIEWER_B, Script, env  # noqa: F401 - env is a fixture
from .waits import beating, until

# A run that ends on this error goes to the task's next candidate.
LOST = "ServiceLost"


def _done(events: list) -> tuple[set[str], set[str]]:
    """The names of the activities a history holds that ended with a result, and of those still going."""
    names = {
        e.event_id: e.activity_task_scheduled_event_attributes.activity_type.name
        for e in events
        if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED
    }
    done = {
        e.activity_task_completed_event_attributes.scheduled_event_id
        for e in events
        if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_COMPLETED
    }
    return {names[n] for n in done}, {name for n, name in names.items() if n not in done}


def _back(events: list) -> bool:
    """Whether a run's result is back with the workflow."""
    return "run_harness" in _done(events)[0] and events[-1].event_type == EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED


def _waits_on_base(events: list) -> bool:
    """Whether the review loop waits for the base's checks and for nothing else."""
    done, going = _done(events)
    return (
        "review_policy" in done
        and going == {"run_base_checks"}
        and events[-1].event_type == EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED
    )


def _waits(events: list) -> bool:
    """Whether the workflow waits before it takes a run up again."""
    return any(e.event_type == EventType.EVENT_TYPE_TIMER_STARTED for e in events)


@dataclass
class Task:
    """One task whose cancel comes at a chosen moment. The step named `held` stops at its first call until the workflow
    has ended, and `there` is set as it is called."""

    script: Script
    held: str = ""
    # Which calls of the held step stop, by what they were given.
    holds: Callable[[object], bool] = lambda given: True
    attempts: int = 1
    earlier: list[Attempt] = field(default_factory=list)
    # How each run ends, by the end of its id: an error's type, a result's end reason, or "" for a run that goes on
    # until it is canceled. A run not listed finishes.
    ends: dict[str, list[str]] = field(default_factory=dict)
    # What each result says in turn that its run's grant spent. None left: $1.00.
    costs: list[str] = field(default_factory=list)
    # What each cleanup answers in turn, "fails" for one that fails each try. None left: $0.50.
    cleanups: list[str | None] = field(default_factory=list)
    there: asyncio.Event = field(default_factory=asyncio.Event)
    over: asyncio.Event = field(default_factory=asyncio.Event)
    started: list[str] = field(default_factory=list)
    # The grant each run started with and the most it could spend, and the grant each cleanup closed.
    granted: list[tuple[str, Decimal]] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    stored: dict[str, AttemptRecord] = field(default_factory=dict)
    statuses: list[str] = field(default_factory=list)

    async def _hold(self, step: str, given: object) -> None:
        if step == self.held and not self.there.is_set() and self.holds(given):
            self.there.set()
            await self.over.wait()

    def activities(self) -> list:
        base = [*self.script.activities(), *_task_activities(True, "")]
        by_name = {_Definition.from_callable(a).name: a for a in base}

        @activity.defn(name="load_task")
        async def load_task(task_id: str) -> TaskSpec:
            spec = await by_name["load_task"](task_id)
            spec.attempts, spec.retries = self.attempts, 1 if self.earlier else 0
            return spec

        @activity.defn(name="resume_state")
        async def resume_state(task_id: str) -> ResumeState:
            return ResumeState(attempts=list(self.earlier))

        @activity.defn(name="route")
        async def route(request: RouteRequest) -> RouteResult:
            result = await by_name["route"](request)
            result.candidates = [AUTHOR, REVIEWER_B]
            return result

        @activity.defn(name="run_harness")
        async def run_harness(request: HarnessRequest) -> HarnessResult:
            run = request.run_id.rsplit(":", 1)[1]
            self.started.append(run)
            self.granted.append((request.grant_id.rsplit(":", 1)[1], Decimal(request.spend_limit_usd)))
            ends = self.ends.get(run, [])
            end = ends.pop(0) if ends else "completed"
            if end == "":
                self.there.set()
                await beating(self.over, 60)
            if end in (LOST, "WorkerShutdown", "HarnessUnavailable"):
                raise ApplicationError(f"{end}: it stopped", type=end, non_retryable=True)
            result = await by_name["run_harness"](request)
            result.end_reason, result.status = end, "FINISHED" if end == "completed" else "ERROR"
            if self.costs:
                result.grant_spent_usd = self.costs.pop(0)
            return result

        @activity.defn(name="cleanup_run")
        async def cleanup_run(run_id: str, grant: str = "") -> CleanupResult:
            self.closed.append(grant or run_id)
            await self._hold("cleanup_run", run_id)
            answer = self.cleanups.pop(0) if self.cleanups else "0.50"
            if answer == "fails":
                raise ApplicationError("docker did not answer", type="SandboxError", non_retryable=True)
            return CleanupResult(grant_spent_usd=answer)

        @activity.defn(name="record_attempt")
        async def record_attempt(record: AttemptRecord) -> None:
            await self._hold("record_attempt", record)
            if self.over.is_set():
                return
            stored_attempt(record)
            self.stored.setdefault(record.attempt.run_id.rsplit(":", 1)[1], record)

        @activity.defn(name="known_base_checks")
        async def known_base_checks(request: BaseChecksRequest) -> BaseChecksResult:
            await self._hold("known_base_checks", request)
            return await by_name["known_base_checks"](request)

        @activity.defn(name="run_base_checks")
        async def run_base_checks(request: BaseChecksRequest) -> BaseChecksResult:
            if self.held == "run_base_checks":
                self.there.set()
                await beating(self.over, 60)
            return await by_name["run_base_checks"](request)

        @activity.defn(name="set_task_status")
        async def set_task_status(request: TaskStatusRequest) -> str:
            self.statuses.append(request.status)
            return request.status

        own = [load_task, resume_state, route, run_harness, cleanup_run, record_attempt]
        own += [known_base_checks, run_base_checks, set_task_status]
        names = {_Definition.from_callable(a).name for a in own}
        return [*(a for name, a in by_name.items() if name not in names), *own]

    async def run(
        self,
        env,  # noqa: F811 - the fixture
        record: str = "",
        cancel: bool = True,
        when: Callable[[list], bool] | None = None,
        **worker: object,
    ) -> None:
        """Runs the task to its end. cancel: it is canceled once the held step is called, or a run that goes on has
        started, and then once `when` says so of its history. record: the history's name, when it is one that
        test_replay.py replays."""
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
            try:
                if cancel:
                    if when is not _waits:
                        await asyncio.wait_for(self.there.wait(), 30)
                    if when is not None:

                        async def so() -> bool:
                            return when((await handle.fetch_history()).events)

                        await until(so, "where its cancel comes")
                    await handle.cancel()
                    with pytest.raises(WorkflowFailureError):
                        await handle.result()
                else:
                    await handle.result()
            finally:
                self.over.set()
            history = await handle.fetch_history()
        path = HISTORIES / f"{record}.json"
        if record and os.environ.get("MH_RECORD_HISTORIES") and not path.exists():
            path.write_text(_public(history.to_json()))

    def told(self) -> dict[str, tuple[str, Decimal]]:
        """What each run's record says it ended on and spent."""
        return {
            run: (r.harness.end_reason if r.harness else r.ended_on, Decimal(r.attempt.spent_usd))
            for run, r in self.stored.items()
        }


async def test_a_cancel_during_a_failed_runs_cleanup_records_the_run(env):  # noqa: F811 - the fixture
    task = Task(Script(), held="cleanup_run", ends={"run-1": [LOST]}, cleanups=["2.40"])

    await task.run(env, record="patched-cancel-meets-cleanup")

    assert task.told() == {"run-1": (LOST, Decimal("2.40"))}
    assert task.stored["run-1"].attempt.attempt == 1
    assert (task.started, task.statuses) == (["run-1"], ["running", "canceled"]), "no other candidate starts"


async def test_a_cancel_while_a_finished_run_is_recorded_records_it(env):  # noqa: F811 - the fixture
    """The database is down as the run is recorded, so nothing has stored it when the cancel ends that wait."""
    task = Task(Script(), held="record_attempt")

    await task.run(env, record="patched-cancel-meets-record")

    assert task.told() == {"run-1": ("completed", Decimal("1.00"))}
    assert (task.started, task.statuses) == (["run-1"], ["running", "canceled"])


async def test_a_cancel_beside_a_finished_parallel_attempt_records_every_attempt(env):  # noqa: F811 - the fixture
    """The first attempt finished, and the second goes on until the cancel stops it."""
    task = Task(Script(), attempts=2, ends={"run-2": [""]}, cleanups=["0.70"])

    await task.run(env, record="patched-cancel-meets-parallel", when=_back)

    assert task.told() == {"run-1": ("completed", Decimal("1.00")), "run-2": ("", Decimal("0.70"))}
    assert sorted(task.started) == ["run-1", "run-2"] and task.statuses == ["running", "canceled"]


async def test_a_cancel_as_parallel_attempts_are_recorded_leaves_none_out(env):  # noqa: F811 - the fixture
    task = Task(Script(), held="record_attempt", attempts=2)

    await task.run(env)

    assert task.told() == {"run-1": ("completed", Decimal("1.00")), "run-2": ("completed", Decimal("1.00"))}
    assert task.statuses == ["running", "canceled"]


async def test_a_cancel_in_the_wait_to_take_a_run_up_again_counts_what_its_result_said(env):  # noqa: F811
    """The run ended on Muxxy's side with a result, and its cleanup, on another worker, knows no cost."""
    task = Task(Script(), ends={"run-1": ["harness_error"]}, cleanups=[None])

    await task.run(env, when=_waits)

    assert task.told() == {"run-1": ("harness_error", Decimal("1.00"))}
    assert (task.started, task.statuses) == (["run-1"], ["running", "canceled"])


async def test_a_run_canceled_after_it_was_taken_up_again_counts_its_whole_limit_when_no_one_knows(env):  # noqa: F811
    """What its earlier go spent is known, and what it spent since is not."""
    task = Task(Script(), ends={"run-1": ["harness_error", ""]}, cleanups=[None])

    await task.run(env)

    assert task.told() == {"run-1": ("", Decimal("10.00"))}
    assert task.started == ["run-1", "run-1"]


async def test_a_cancel_in_the_wait_for_a_restarted_worker_records_the_run(env, monkeypatch):  # noqa: F811
    """A workflow from before the run-failure-owner patch waits for the worker on a path of its own."""
    patched = workflow.patched
    monkeypatch.setattr(workflow, "patched", lambda name: name != "run-failure-owner" and patched(name))
    task = Task(Script(), ends={"run-1": ["WorkerShutdown"]}, cleanups=["0.90"])

    await task.run(env, when=_waits, workflow_runner=UnsandboxedWorkflowRunner())

    assert task.told() == {"run-1": ("WorkerShutdown", Decimal("0.90"))}
    assert (task.started, task.statuses) == (["run-1"], ["running", "canceled"])


async def test_a_cancel_as_the_base_is_asked_about_starts_no_run(env):  # noqa: F811 - the fixture
    task = Task(Script(), held="known_base_checks")

    await task.run(env, record="patched-no-run-after-cancel")

    assert (task.started, task.stored, task.statuses) == ([], {}, ["running", "canceled"])


async def test_a_cancel_as_a_review_waits_for_the_bases_checks_starts_no_review(env):  # noqa: F811 - the fixture
    script = Script(verdicts=[CLEAN], base_missing=True)
    task = Task(script, held="run_base_checks")

    await task.run(env, when=_waits_on_base)

    assert task.told() == {"run-1": ("completed", Decimal("1.00"))}
    assert task.started == ["run-1"] and task.statuses[-1] == "canceled"


def _attempt(number: int) -> Attempt:
    return Attempt(number, "standard", AUTHOR.label, f"run-task-t-1:run-{number}", "final", "it failed", "1.00")


async def test_runs_are_numbered_after_the_highest_earlier_one(env):  # noqa: F811 - the fixture
    """Two attempts ran at once before, and the first was never recorded. Counted, the next run was the second again,
    and the store kept the earlier one's record."""
    task = Task(Script(verdicts=[CLEAN]), earlier=[_attempt(2)])

    await task.run(env, record="patched-numbers-after-highest", cancel=False)

    assert task.started == ["run-3", "run-4"], "its own run, then its review"
    assert [r.attempt.attempt for r in task.stored.values()] == [3, 4]


async def test_parallel_attempts_are_numbered_after_the_highest_earlier_run(env):  # noqa: F811 - the fixture
    task = Task(Script(verdicts=[CLEAN]), attempts=2, earlier=[_attempt(2)], ends={"run-3": [LOST]})

    await task.run(env, cancel=False)

    assert sorted(task.started[:2]) == ["run-3", "run-4"] and task.started[2:] == ["run-5"]
