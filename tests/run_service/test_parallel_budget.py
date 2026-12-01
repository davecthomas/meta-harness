# Created by the meta-harness in run t-4a782c89b7e2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Parallel first runs reserve their shares of what the goal has left before they start.

The workflow runs against scripted activities, with a stand-in for the goal's budget that says how many of the
asked-for runs fit. The reservation itself, under the goal's lock, is tested against Postgres below.
"""

import asyncio
import os
from decimal import Decimal

from temporalio import activity
from temporalio.activity import _Definition

from meta_harness.run_service.budget_activities import GoalBudget, ParallelRequest
from meta_harness.run_service.shared import OperatorMessage, RouteRequest, RouteResult, TaskSpec
from meta_harness.run_service.workflows import RunTask

from .test_budget_hold import World, _answer, _start
from .test_replay import HISTORIES, _public
from .test_review_loop import AUTHOR, CLEAN, QUEUE, REVIEWER_B, Script, env  # noqa: F401 - env is a fixture


class ParallelWorld(World):
    """A task asked for two parallel attempts: the goal's answers, and the requests it was asked."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.asked: list[ParallelRequest] = []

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

        replaced = {"load_task", "route"}
        kept = [a for a in base if _Definition.from_callable(a).name not in replaced]
        return [*kept, load_task, route, goal_parallel_budget]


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
    assert held.waiting and "goal g-1 has spent $2.00 of its $10.00 budget" in held.reason
    assert not resumed.waiting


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
            return {"events": [{"payload": {"spent_usd": "2.00"}}] if task_id == names[0] else []}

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
