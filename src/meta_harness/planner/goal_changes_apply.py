# Created by the meta-harness in run t-5b6f3a5d5b42:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What a saved goal change does to the plan.

A change revises the plan the way Plan again with a note does, by the goal's state:

    planning, no run drafting   start a revising run now, with the change as its note
    planning, a run drafting    start none: the change waits for that run's plan to be saved
    active or stalled           the goal goes back to planning, then a revising run starts; running tasks go on
    paused with its plan only   a revising run starts, and the goal stays paused

Any other goal (paused before it started, over budget) only keeps the change. The run spends from the goal's
planning budget, as Plan again does.
"""

import asyncio
from typing import Any, Awaitable, Callable

from meta_harness.planner import goal_moves, plan_review, planning
from meta_harness.tasks.client import TaskClient


def applier(
    load: Callable[[str], dict],
    plan_again: Callable[..., Awaitable[dict]],
    issues_of: Callable[[dict], Awaitable[list]],
    tasks: TaskClient,
    events: Any,
) -> Callable[[str, str, str], Awaitable[None]]:
    """Returns apply(goal_id, who, text), which starts the revising run a saved change asks for, when one is due.
    plan_again(goal_id, who, back=False) is the planner's move of a goal under way back to planning."""

    async def apply(goal_id: str, who: str, text: str) -> None:
        goal = await asyncio.to_thread(load, goal_id)
        status = goal["status"]
        under_way = status in ("active", "stalled")
        if not (under_way or status == "planning" or goal_moves.planned_only(goal)):
            return
        if goal.get("plan_task_id"):
            return
        if under_way:
            goal = await plan_again(goal_id, who)
        try:
            await planning.start(
                goal, tasks, events, who, note=text, issues=await issues_of(goal), unasked=who == plan_review.PLANNER
            )
        except Exception:
            # Its run did not start: the goal goes back to work under the plan it has.
            if under_way and not (await asyncio.to_thread(load, goal_id)).get("plan_task_id"):
                await plan_again(goal_id, who, back=True)
            raise

    return apply
