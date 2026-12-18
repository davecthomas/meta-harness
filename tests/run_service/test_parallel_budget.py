# Created by the meta-harness in run t-4a782c89b7e2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Parallel first runs reserve their shares of what the goal has left before they start.

The workflow runs against scripted activities, with a stand-in for the goal's budget that says how many of the
asked-for runs fit. The reservation itself, under the goal's lock, is tested against Postgres below.
"""

import asyncio
import os
from decimal import Decimal

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness import budget_request
from meta_harness.run_service import budget_activities
from meta_harness.run_service.budget_activities import GoalBudget, ParallelRequest
from meta_harness.run_service.shared import OperatorMessage, RouteRequest, RouteResult, TaskSpec, TaskStatusRequest
from meta_harness.run_service.workflows import RunTask
from meta_harness.tasks.client import TaskApiError

from . import waits
from .test_budget_hold import World, _answer, _start
from .test_replay import HISTORIES, _public
from .test_review_loop import AUTHOR, CLEAN, QUEUE, REVIEWER_B, Script, env  # noqa: F401 - env is a fixture


class ParallelWorld(World):
    """A task asked for two parallel attempts: the goal's answers, the requests it was asked, and each status the
    task was moved to."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.asked: list[ParallelRequest] = []
        self.statuses: list[TaskStatusRequest] = []

    def activities(self) -> list:
        world = self
        base = super().activities()
        by_name = {_Definition.from_callable(a).name: a for a in base}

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

        @activity.defn(name="goal_parallel_budget")
        async def goal_parallel_budget(request: ParallelRequest) -> GoalBudget:
            world.asked.append(request)
            return world.budgets.pop(0) if len(world.budgets) > 1 else world.budgets[0]

        @activity.defn(name="set_task_status")
        async def set_task_status(request: TaskStatusRequest) -> str:
            world.statuses.append(request)
            return request.status

        replaced = {"load_task", "route", "set_task_status"}
        kept = [a for a in base if _Definition.from_callable(a).name not in replaced]
        return [*kept, load_task, route, goal_parallel_budget, set_task_status]


def _fits(fit: int, **kwargs) -> GoalBudget:
    return GoalBudget("10", "2", 1, block_at="10", fit=fit, run_usd="5.0000", left_usd="8", **kwargs)


async def test_a_goal_with_room_for_one_share_starts_one_run(env):  # noqa: F811
    world = ParallelWorld(Script(verdicts=[CLEAN]), goal_id="g-1", budgets=[_fits(1)])
    worker, handle = await _start(env, world, "par-one")
    try:
        result = await handle.result()
        history = await handle.fetch_history()
    finally:
        await worker.__aexit__(None, None, None)

    assert world.asked == [ParallelRequest("g-1", 2, "5.0000")], "equal shares of the $10 limit, for both runs"
    assert [a.candidate for a in result.attempts[:1]] == [AUTHOR.label]
    first_runs = [r for r in world.script.runs if r.prompt not in ("review", "fix")]
    assert len(first_runs) == 1, "the second first run never started"
    assert Decimal(world.script.runs[0].spend_limit_usd) == Decimal("5.0000")
    assert not world.holds
    path = HISTORIES / "patched-parallel-goal-budget.json"
    if os.environ.get("MH_RECORD_HISTORIES") and not path.exists():
        path.write_text(_public(history.to_json()))


async def test_a_goal_with_room_for_none_holds_the_task_until_it_has_room(env):  # noqa: F811
    world = ParallelWorld(Script(verdicts=[CLEAN]), goal_id="g-1", budgets=[_fits(0), _fits(1)])
    worker, handle = await _start(env, world, "par-none")
    try:
        await asyncio.wait_for(world.held.wait(), timeout=30)
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=1, text="raise:10", when="budget"))
        result = await handle.result()
    finally:
        await worker.__aexit__(None, None, None)

    assert result.outcome == "clean"
    held, resumed = world.holds
    assert held.waiting and "goal g-1 has $8.00 left of its $10.00 budget" in held.reason
    assert not resumed.waiting


async def test_a_parallel_hold_among_three_running_tasks_states_the_goals_amount_once(env):  # noqa: F811
    # $3 left once $5 is held for the goal's other two tasks' runs: what the goal has, never each task's share.
    short = GoalBudget("10", "2", 3, block_at="10", granted_usd="5", fit=0, run_usd="5.0000", left_usd="3")
    world = ParallelWorld(Script(verdicts=[CLEAN]), goal_id="g-1", budgets=[short, _fits(1)])
    worker, handle = await _start(env, world, "par-three")
    try:
        await _answer(handle, world, "raise")
        await handle.result()
    finally:
        await worker.__aexit__(None, None, None)

    held = world.holds[0]
    assert held.reason == (
        "a parallel run needs about $5.00, and goal g-1 has $3.00 left of its $10.00 budget, after $5.00 held for "
        "its other tasks' runs. Raise the goal's budget, or end the task. " + budget_request.SHARES_GROW
    )
    assert "each of its 3 running tasks" not in held.reason
    asked = budget_request.parse(held.reason)
    assert (asked["for"], asked["goal_left_usd"]) == ("goal", "3.00") and "share_usd" not in asked


async def test_an_operator_can_end_a_task_held_for_its_parallel_runs(env):  # noqa: F811
    world = ParallelWorld(Script(verdicts=[CLEAN]), goal_id="g-1", budgets=[_fits(0)])
    worker, handle = await _start(env, world, "par-end")
    try:
        await _answer(handle, world, "end")
        try:
            await handle.result()
            raise AssertionError("the task should have ended")
        except Exception as err:  # noqa: BLE001 - the workflow's failure
            assert "no budget left for the parallel runs" in str(err.__cause__ or err)
    finally:
        await worker.__aexit__(None, None, None)

    assert world.script.runs == []


async def test_a_raise_while_held_for_the_parallel_runs_is_the_limit_the_review_loop_runs_under(env):  # noqa: F811
    # Two runs of $5, each half the $10 limit, and room for none. The operator raises the task's limit to $20, and
    # then the goal has room for one run of $10. A goal with no budget caps the review after it.
    room = GoalBudget(fit=1, run_usd="10.0000")
    world = ParallelWorld(Script(verdicts=[CLEAN]), goal_id="g-1", budgets=[_fits(0), room])
    worker, handle = await _start(env, world, "par-raise")
    try:
        await _answer(handle, world, "raise:20")
        result = await handle.result()
        history = await handle.fetch_history()
    finally:
        await worker.__aexit__(None, None, None)

    assert result.outcome == "clean"
    assert [Decimal(r.run_usd) for r in world.asked] == [Decimal(5), Decimal(10)], "a share is half of each limit"
    first = next(r for r in world.script.runs if r.prompt not in ("review", "fix"))
    review = next(r for r in world.script.runs if r.prompt == "review")
    assert Decimal(first.spend_limit_usd) == Decimal(10)
    assert Decimal(review.spend_limit_usd) == Decimal(19), "the raised $20 less the first run's $1, not $10 less it"
    # The path behind the parallel-raise-kept patch, recorded for the replay test (its docstring says how).
    path = HISTORIES / "patched-parallel-raise-kept.json"
    if os.environ.get("MH_RECORD_HISTORIES") and not path.exists():
        path.write_text(_public(history.to_json()))


async def test_an_answer_that_starts_no_parallel_run_holds_the_task_again_with_what_is_short_now(env):  # noqa: F811
    world = ParallelWorld(Script(verdicts=[CLEAN]), goal_id="g-1", budgets=[_fits(0), _fits(0), _fits(1)])
    worker, handle = await _start(env, world, "par-again")
    try:
        await _answer(handle, world, "raise:20")
        await waits.until(lambda: len(world.holds) > 1, "a second budget hold")
        # The goal's budget was raised: the goal tells its held tasks to look again, with a raise and no amount.
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=2, text="raise", when="budget"))
        result = await handle.result()
        history = await handle.fetch_history()
    finally:
        await worker.__aexit__(None, None, None)

    assert result.outcome == "clean"
    first, again, resumed = world.holds
    assert first.waiting and first.reason.startswith("a parallel run needs about $5.00")
    assert again.waiting and again.reason.startswith("a parallel run needs about $10.00"), "the raised limit's share"
    for held in (first, again):
        asked = budget_request.parse(held.reason)
        assert asked and asked["for"] == "goal", "the console offers the goal's budget, read from the reason"
        assert held.reason.endswith("Raise the goal's budget, or end the task. " + budget_request.SHARES_GROW)
    assert not resumed.waiting
    assert Decimal(world.script.runs[0].spend_limit_usd) == Decimal(10)
    # The path behind the parallel-hold-again patch, recorded for the replay test (its docstring says how).
    path = HISTORIES / "patched-parallel-hold-again.json"
    if os.environ.get("MH_RECORD_HISTORIES") and not path.exists():
        path.write_text(_public(history.to_json()))


async def test_a_parallel_hold_nobody_answers_ends_the_task_after_a_day(env):  # noqa: F811
    world = ParallelWorld(Script(verdicts=[CLEAN]), goal_id="g-1", budgets=[_fits(0)])
    worker, handle = await _start(env, world, "par-day")
    try:
        with pytest.raises(WorkflowFailureError) as failed:
            await handle.result()
    finally:
        await worker.__aexit__(None, None, None)

    assert "no budget left for the parallel runs" in str(failed.value.cause)
    assert world.script.runs == []
    assert len(world.asked) == 288, "it looked at the goal's budget at once, then every five minutes for a day"
    ended = world.statuses[-1]
    assert (ended.status, ended.reason_kind) == ("failed", "goal_budget_ended")
    assert ended.reason_facts == {"ended": "no one raised the budget within 24 hours"}
    assert not world.holds[-1].waiting and world.holds[-1].reason.endswith("no one raised the budget within 24 hours")


@pytest.mark.parametrize(
    ("run", "asked"),
    [
        (budget_activities.goal_parallel_budget, ParallelRequest("g-1", 2, "5.0000")),
        (budget_activities.goal_budget, "g-1"),
    ],
)
async def test_a_goal_budget_that_cannot_be_read_is_retried_and_a_refusal_is_not(monkeypatch, run, asked):
    def down(*args):
        raise RuntimeError("the planner is down")

    monkeypatch.setattr(budget_activities, "_goal_budget", down)
    with pytest.raises(ApplicationError) as unread:
        await ActivityEnvironment().run(run, asked)
    assert unread.value.type == "BudgetUnavailable" and not unread.value.non_retryable
    assert "could not read goal g-1's budget: the planner is down" in str(unread.value)

    def refused(*args):
        raise TaskApiError(404, "no such task")

    monkeypatch.setattr(budget_activities, "_goal_budget", refused)
    with pytest.raises(ApplicationError) as gone:
        await ActivityEnvironment().run(run, asked)
    assert gone.value.type == "TaskApiError" and gone.value.non_retryable

    def unreachable(*args):
        raise TaskApiError(503, "unavailable")

    monkeypatch.setattr(budget_activities, "_goal_budget", unreachable)
    with pytest.raises(ApplicationError) as later:
        await ActivityEnvironment().run(run, asked)
    assert later.value.type == "TaskApiError" and not later.value.non_retryable


def test_parallel_runs_reserve_what_fits_under_the_goals_lock(monkeypatch, conn):
    from meta_harness import migrations
    from meta_harness.events import client as events_client
    from meta_harness.planner import client as planner_client
    from meta_harness.run_service import budget_activities, goal_grants

    migrations.apply(conn)
    goal_id = f"g-{id(conn)}-p"
    names = [f"{goal_id}-a", f"{goal_id}-b"]

    class Goals:
        def __init__(self, **kwargs):
            pass

        def get(self, goal_id):
            return {"max_usd": "20.0000", "budget_mode": "block", "budget_block_at": "20.00"}

    class Tasks:
        def list(self, statuses, goal_id, limit):
            return [{"id": t, "status": "running", "max_usd": "50"} for t in names]

    class Events:
        def __init__(self, **kwargs):
            pass

        def read(self, from_position, limit, task_id=None, event_type=None):
            # The event service takes several task ids at once, and each event names its task.
            ids = (task_id or "").split(",")
            return {"events": [{"task_id": one, "payload": {"spent_usd": "2.00"}} for one in ids if one == names[0]]}

    monkeypatch.setattr(planner_client, "GoalsClient", Goals)
    monkeypatch.setattr(events_client, "EventClient", Events)
    monkeypatch.setattr(budget_activities, "_tasks", lambda: Tasks())
    monkeypatch.setattr(budget_activities, "_spend_limit", lambda task: "50.00")

    # $18 left. The first task takes 3 runs of $5 of it, in one grant.
    first = budget_activities._goal_budget(goal_id, names[0], 4, Decimal("5"))
    assert first.fit == 3 and goal_grants.outstanding(conn, goal_id, [names[0]]) == Decimal("15")
    # The second finds $3 left after the first's grant: no room for a $5 run, and nothing granted to it.
    second = budget_activities._goal_budget(goal_id, names[1], 2, Decimal("5"))
    assert second.fit == 0 and Decimal(second.granted_usd) == 15
    assert goal_grants.outstanding(conn, goal_id, names) == Decimal("15")
    # Asking again replaces the task's own grant: it is never counted against itself.
    assert budget_activities._goal_budget(goal_id, names[0], 2, Decimal("5")).fit == 2
    assert goal_grants.outstanding(conn, goal_id, names) == Decimal("10")
    for name in names:
        goal_grants.release(name)
