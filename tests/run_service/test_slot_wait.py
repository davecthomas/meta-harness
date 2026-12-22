"""A run waits for its sandbox's slot before it starts, says so on its task (RunTask._take_slot), and gives the slot
back once it is over (RunTask._give_back_once_over).

The scheduler is a stand-in: it gives a run its slot at once while it has one free, else once the test frees one,
and the test then tells the workflow as an admission pass does (scheduler/admission.py). No release of a Lease step
reaches it. Each test acts once the run has asked, or once the task says that it waits."""

import asyncio
import contextlib
import dataclasses
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowFailureError, WorkflowHandle
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from meta_harness import said, shown
from meta_harness.run_service.activities import NOT_TAKEN, SERVICE_LOST
from meta_harness.run_service.shared import (
    AttemptRecord,
    DeliverRequest,
    HarnessRequest,
    HarnessResult,
    OperatorMessage,
    RunTaskInput,
    SlotRequest,
    TaskStatusRequest,
    run_id_for,
)
from meta_harness.run_service.workflows import MESSAGE_AGAIN, SLOT_AGAIN, SLOT_SOON, SLOT_WAITS, RunTask

from . import waits
from .test_goal_pause import _record, parallel
from .test_replay import _task_activities
from .test_review_loop import CHANGES, CLEAN, QUEUE, Script, env  # noqa: F401 - env is a fixture
from .waits import beating

PAST_A_MOMENT = SLOT_SOON + timedelta(seconds=5)


class World:
    """A scheduler with so many slots free, and what the task did: the runs it started, each ask for a slot, the
    slots given up, the statuses it wrote and the runs it recorded, with `did` keeping the order of them all."""

    def __init__(self, free: int = 0) -> None:
        self.free = free
        self.given: set[str] = set()
        self.asks: list[str] = []
        self.gave_up: list[str] = []
        self.tries_to_give_up = 0
        self.runs: list[HarnessRequest] = []
        self.statuses: list[TaskStatusRequest] = []
        self.recorded: list[AttemptRecord] = []
        self.cleaned: list[str] = []
        self.offers: list[DeliverRequest] = []
        self.did: list[str] = []
        # Set once a run in progress took a message.
        self.taken = asyncio.Event()
        # What a run's end is, given its request and its own result; an error to raise in its place.
        self.ends: Callable[[HarnessRequest, HarnessResult], HarnessResult] = lambda request, result: result
        # Whether the scheduler answers, and takes a slot back, and whether the task service takes the words of a wait.
        self.answers = True
        self.takes_back = True
        self.takes_the_wait = True

    def marks(self) -> list[str | None]:
        """What the task was said to wait on, each time that changed."""
        return [s.waiting_on for s in self.statuses if s.waiting_on is not None]

    def activities(self, base: list) -> list:
        """The task's stand-in activities with this world's in their place."""
        by_name = {_Definition.must_from_callable(a).name: a for a in base}

        @activity.defn(name="ask_run_slot")
        async def ask_run_slot(request: SlotRequest) -> bool:
            assert request.task_id.startswith("t-")
            if not self.answers:
                raise ApplicationError("could not reach the scheduler", type="Unreachable")
            self.asks.append(request.run_id)
            if request.run_id not in self.given and self.free > 0:
                self.free -= 1
                self.given.add(request.run_id)
            return request.run_id in self.given

        @activity.defn(name="give_up_run_slot")
        async def give_up_run_slot(run_id: str) -> None:
            self.tries_to_give_up += 1
            if not self.takes_back:
                raise ApplicationError("could not reach the scheduler", type="Unreachable")
            self.gave_up.append(run_id)
            self.given.discard(run_id)
            self.did.append("gave_up")

        @activity.defn(name="run_harness")
        async def run_harness(request: HarnessRequest) -> HarnessResult:
            self.runs.append(request)
            self.did.append("run")
            if self.offers and not self.taken.is_set():
                # A message waits for the run, which goes on until it comes.
                assert await beating(self.taken)
            return self.ends(request, await by_name["run_harness"](request))

        @activity.defn(name="set_task_status")
        async def set_task_status(request: TaskStatusRequest) -> str:
            if request.waiting_on and not self.takes_the_wait:
                raise ApplicationError("the task service is down", type="TaskApiError")
            self.statuses.append(request)
            self.did.append(request.reason_kind)
            return request.status

        @activity.defn(name="record_attempt")
        async def record_attempt(record: AttemptRecord) -> None:
            self.recorded.append(record)

        @activity.defn(name="cleanup_run")
        async def cleanup_run(run_id: str):
            self.cleaned.append(run_id)
            self.did.append("cleaned")
            return await by_name["cleanup_run"](run_id)

        @activity.defn(name="deliver_message")
        async def deliver_message(request: DeliverRequest) -> str:
            self.offers.append(request)
            started = any(r.run_id == request.run_id for r in self.runs)
            if not started:
                return f"{NOT_TAKEN}: no sandbox for {request.run_id} is running"
            self.taken.set()
            return "delivered"

        mine = [ask_run_slot, give_up_run_slot, run_harness, set_task_status, record_attempt, cleanup_run]
        mine.append(deliver_message)
        names = {_Definition.must_from_callable(a).name for a in mine}
        return [*(a for name, a in by_name.items() if name not in names), *mine]


@asynccontextmanager
async def _task(
    env: WorkflowEnvironment,  # noqa: F811 - env is the fixture
    world: World,
    name: str,
    script: Script | None = None,
    attempts: bool = False,
) -> AsyncIterator[WorkflowHandle]:
    """A task running on a worker, in this world. attempts: it makes two attempts at once."""
    base = [*(script or Script(verdicts=[CLEAN])).activities(), *_task_activities(True, "")]
    activities = world.activities(parallel(base) if attempts else base)
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities):
        yield await env.client.start_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id=f"t-{name}"), id=f"run-task-{name}", task_queue=QUEUE
        )


async def _says_it_waits(env: WorkflowEnvironment, world: World, asks: int = 1) -> None:  # noqa: F811
    """Waits until the task says it waits for a sandbox: past the moment a free slot takes."""
    await waits.until(lambda: len(world.asks) >= asks, f"ask {asks} for a slot")
    await env.sleep(PAST_A_MOMENT)
    await waits.until(lambda: world.marks()[-1:] == ["sandbox"], "the task's word that it waits for a sandbox")


async def _give(world: World, handle: WorkflowHandle, run_id: str) -> None:
    """Gives the run its slot and tells its workflow, as an admission pass does."""
    world.given.add(run_id)
    await handle.signal(RunTask.slot_given, run_id)


async def test_a_fix_run_waits_while_every_slot_is_in_use_and_starts_once_the_scheduler_gives_it_one(env):  # noqa: F811
    name = "patched-sandbox-slot"
    fix = run_id_for(f"run-task-{name}", 3)
    # The task's run and its review each find a slot free, and the fix run finds none.
    world = World(free=2)
    async with _task(env, world, name, Script(verdicts=[CHANGES, CLEAN], fix_commits=["c1"])) as handle:
        await _says_it_waits(env, world, asks=3)
        assert [r.run_id for r in world.runs] == [run_id_for(f"run-task-{name}", n) for n in (1, 2)]
        waiting = world.statuses[-1]
        assert (waiting.status, waiting.reason_kind) == ("running", SLOT_WAITS)
        before = world.statuses[-2]

        world.free = 1
        await _give(world, handle, fix)
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.outcome != "review_unresolved" and world.runs[2].run_id == fix
    assert world.asks == [r.run_id for r in world.runs], "each run asks once, before it starts"
    assert world.marks() == ["sandbox", ""]
    after = next(s for s in world.statuses if s.waiting_on == "")
    assert (after.reason, after.reason_kind, after.reason_facts) == (
        before.reason,
        before.reason_kind,
        before.reason_facts,
    ), "the task says again what it does, as before the wait"
    marked = world.did.index(SLOT_WAITS)
    assert world.did[marked : marked + 3] == [SLOT_WAITS, before.reason_kind, "run"]
    assert world.gave_up == world.asks[: len(world.gave_up)] and fix in world.gave_up, "each gives its slot back once"
    _record(name, history)


async def test_a_run_whose_slot_comes_within_seconds_says_nothing_of_the_wait(env):  # noqa: F811
    world = World()
    async with _task(env, world, "slot-soon") as handle:
        await waits.until(lambda: len(world.asks) == 1, "the first ask")
        world.free = 9
        await _give(world, handle, world.asks[0])
        await handle.result()
    assert world.marks() == [] and len(world.runs) == 2


async def test_a_word_from_the_scheduler_that_is_lost_is_made_up_for_by_asking_again(env):  # noqa: F811
    world = World()
    async with _task(env, world, "slot-word-lost") as handle:
        await _says_it_waits(env, world)
        world.free = 9
        await env.sleep(SLOT_AGAIN)
        await handle.result()
    first = world.runs[0].run_id
    assert world.asks[:2] == [first, first] and world.marks() == ["sandbox", ""]


async def test_a_task_canceled_while_its_run_waits_ends_canceled_with_no_run_to_stop_or_count(env):  # noqa: F811
    world = World()
    async with _task(env, world, "slot-canceled") as handle:
        await _says_it_waits(env, world)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        await waits.until(lambda: world.gave_up == world.asks, "the end of the run's wait for a slot")
    assert world.statuses[-1].status == "canceled"
    assert world.runs == [] and world.recorded == [] and world.cleaned == []


async def test_a_run_gives_its_slot_back_only_once_its_last_try_is_over(env):  # noqa: F811
    """A deploy that stops the worker under a run fails its activity's try, and the next try goes on in the sandbox."""
    world = World(free=9)

    def ends(request: HarnessRequest, result: HarnessResult) -> HarnessResult:
        if len(world.runs) == 1:
            raise ApplicationError("the worker stopped", type="HarnessUnavailable")
        return result

    world.ends = ends
    async with _task(env, world, "slot-tried-again") as handle:
        await handle.result()
        await waits.until(lambda: bool(world.gave_up), "the slot given back")
    first = world.runs[0].run_id
    assert [r.run_id for r in world.runs[:2]] == [first, first]
    assert world.gave_up[0] == first and world.gave_up.count(first) == 1
    assert "gave_up" not in world.did[: world.did.index("run") + 2]


async def test_a_run_that_failed_gives_its_slot_back_once_it_is_cleaned_up(env):  # noqa: F811
    world = World(free=9)

    def ends(request: HarnessRequest, result: HarnessResult) -> HarnessResult:
        if len(world.runs) == 1:
            raise ApplicationError("its database stopped", type=SERVICE_LOST, non_retryable=True)
        return result

    world.ends = ends
    async with _task(env, world, "slot-failed") as handle:
        with contextlib.suppress(WorkflowFailureError):
            await handle.result()
        await waits.until(lambda: bool(world.gave_up), "the slot given back")
    first = world.runs[0].run_id
    assert world.gave_up[0] == first and world.cleaned == [first]
    assert world.did.index("cleaned") < world.did.index("gave_up")


async def test_a_slot_that_cannot_be_given_back_fails_no_task_and_delays_none(env, caplog):  # noqa: F811
    world = World(free=1)
    world.takes_back = False
    async with _task(env, world, "slot-not-taken-back") as handle:
        await _says_it_waits(env, world, asks=2)
        # Every try the retry policy allows, which takes about eleven minutes.
        await env.sleep(SLOT_AGAIN * 2)
        await waits.until(lambda: "could not give the run's sandbox slot back" in caplog.text, "the warning")
        first, review = world.asks[:2]
        assert first != review and world.gave_up == []
        await _give(world, handle, review)
        result = await handle.result()
    assert result.outcome != "review_unresolved" and len(world.runs) == 2


async def test_a_pause_while_a_run_waits_gives_up_its_place_and_the_run_asks_again_on_resume(env):  # noqa: F811
    world = World()
    async with _task(env, world, "slot-paused") as handle:
        await _says_it_waits(env, world)
        run_id = world.asks[0]
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="", when="pause"))
        await waits.until(lambda: "paused_with_goal" in world.did, "the hold for its paused goal")
        assert world.gave_up == [run_id] and world.marks() == ["sandbox", ""], "a paused task waits for its goal"
        # A slot that was on its way as the goal paused starts nothing.
        await _give(world, handle, run_id)
        await waits.settled(handle)
        assert world.runs == []

        world.given.clear()
        world.free = 9
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=2, text="", when="resume"))
        await handle.result()

    assert world.asks[:2] == [run_id, run_id] and world.runs[0].run_id == run_id
    assert world.offers == [], "there was no run to stop"


async def test_parallel_attempts_each_ask_for_a_slot_and_share_one_mark(env):  # noqa: F811
    name = "slot-parallel"
    first, second = (run_id_for(f"run-task-{name}", n) for n in (1, 2))
    world = World()
    async with _task(env, world, name, attempts=True) as handle:
        await _says_it_waits(env, world, asks=2)
        assert sorted(world.asks) == [first, second]
        await _give(world, handle, first)
        await waits.until(lambda: len(world.runs) == 1, "the first attempt's run")
        await waits.settled(handle)
        assert world.marks() == ["sandbox"], "the other attempt still waits"

        await _give(world, handle, second)
        await waits.until(lambda: "attempts_to_pick" in world.did, "the pick")
        world.free = 9
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="1", when="choose"))
        await handle.result()

    assert world.marks() == ["sandbox", ""]
    assert sorted(r.run_id for r in world.runs[:2]) == [first, second]


async def test_a_scheduler_that_is_down_fails_no_task_and_the_run_starts_without_its_slot(env, caplog):  # noqa: F811
    world = World()
    world.answers = False
    async with _task(env, world, "slot-scheduler-down") as handle:
        result = await handle.result()
    assert result.outcome != "review_unresolved" and len(world.runs) == 2
    assert "could not ask for the run's sandbox slot, so the run starts without one" in caplog.text


async def test_a_wait_the_task_service_cannot_be_told_of_holds_no_run_up(env):  # noqa: F811
    world = World()
    world.takes_the_wait = False
    async with _task(env, world, "slot-unsaid") as handle:
        await waits.until(lambda: len(world.asks) == 1, "the first ask")
        world.free = 9
        await env.sleep(PAST_A_MOMENT)
        await _give(world, handle, world.asks[0])
        await handle.result()
    assert len(world.runs) == 2 and world.marks() == []


async def test_a_run_taken_up_again_after_its_sandbox_went_waits_for_a_slot_as_any_run_does(env):  # noqa: F811
    """The run ended on Muxxy's side, which removes its sandbox and gives its slot back. Taken up again, it needs a
    new sandbox."""
    world = World(free=1)
    name = "slot-taken-up"
    first = run_id_for(f"run-task-{name}", 1)

    def ends(request: HarnessRequest, result: HarnessResult) -> HarnessResult:
        if len(world.runs) > 1:
            return result
        world.given.discard(request.run_id)
        return dataclasses.replace(result, status="ERROR", end_reason="harness_error", error="the server stopped")

    world.ends = ends
    async with _task(env, world, name) as handle:
        await waits.until(lambda: len(world.runs) == 1, "the first run")
        await env.sleep(timedelta(seconds=30))
        await _says_it_waits(env, world, asks=2)
        assert len(world.runs) == 1
        world.free = 9
        await _give(world, handle, first)
        await handle.result()
        await waits.until(lambda: bool(world.gave_up), "the slot given back")
    assert [r.run_id for r in world.runs[:2]] == [first, first] and world.marks() == ["sandbox", ""]
    assert "gave_up" not in world.did[: world.did.index("run", world.did.index("run") + 1)], "kept between the two"


async def test_a_task_canceled_while_a_run_taken_up_again_waits_counts_what_the_run_spent(env):  # noqa: F811
    world = World(free=1)

    def ends(request: HarnessRequest, result: HarnessResult) -> HarnessResult:
        world.given.discard(request.run_id)
        return dataclasses.replace(result, status="ERROR", end_reason="harness_error", error="the server stopped")

    world.ends = ends
    async with _task(env, world, "slot-taken-up-canceled") as handle:
        await waits.until(lambda: len(world.runs) == 1, "the first run")
        await env.sleep(timedelta(seconds=30))
        await _says_it_waits(env, world, asks=2)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        await waits.until(lambda: world.gave_up == world.cleaned, "the end of the run's wait for a slot")
    assert world.statuses[-1].status == "canceled" and world.cleaned == [world.runs[0].run_id]
    assert [a.attempt.detail for a in world.recorded] == ["canceled with its task"]


async def test_a_message_for_a_run_that_waits_reaches_it_once_it_starts(env):  # noqa: F811
    world = World()
    async with _task(env, world, "slot-message") as handle:
        await _says_it_waits(env, world)
        await handle.signal(
            RunTask.operator_message, OperatorMessage(message_id=1, text="Use the helper.", when="next_turn")
        )
        await waits.until(lambda: len(world.offers) == 1, "the first offer")
        # Long enough for several more offers, were the run in progress.
        await env.sleep(MESSAGE_AGAIN * 5)
        assert world.runs == [] and len(world.offers) == 1, "the message waits with the run"
        world.free = 9
        await _give(world, handle, world.asks[0])
        await handle.result()
    assert world.taken.is_set()
    assert {o.run_id for o in world.offers} == {world.runs[0].run_id}


def test_the_wait_has_its_words_and_is_no_persons():
    assert SLOT_WAITS in shown.WAITING_KINDS and SLOT_WAITS in said.KINDS
    waiting = {"status": "running", "waiting_on": shown.FOR_SANDBOX, "reason_kind": SLOT_WAITS}
    assert shown.of_task(waiting) == "waiting_for_sandbox" and not shown.working(waiting)
    assert shown.waits_on_person(waiting) == ""
    assert shown.waits_on_person({"status": "running", "waiting_on": "budget"}) == "budget"
