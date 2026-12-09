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


async def revise(
    goal: dict,
    who: str,
    note: str | None,
    *,
    plan_again: Callable[..., Awaitable[dict]],
    load: Callable[[str], dict],
    tasks: TaskClient,
    events: Any,
    issues_of: Callable[[dict], Awaitable[list]],
    before_start: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """The steps Plan again and a saved change share: a goal under way goes back to planning, before_start runs
    (it may refuse), and the revising run starts, held to what planning may spend without asking when Muxxy
    asks. If the run does not start, the goal goes back to work under the plan it has: a goal in planning whose
    old plan stands gets no run of its own (plan_pass)."""
    goal_id = goal["id"]
    moved = goal["status"] in ("active", "stalled") and bool(goal.get("plan_approved_at"))
    if goal["status"] in ("active", "stalled"):
        goal = await plan_again(goal_id, who)
    try:
        if before_start:
            await before_start()
        await planning.start(
            goal, tasks, events, who, note=note, issues=await issues_of(goal), unasked=who == plan_review.PLANNER
        )
    except Exception:
        if moved and not (await asyncio.to_thread(load, goal_id)).get("plan_task_id"):
            await plan_again(goal_id, who, back=True)
        raise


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
        if not (status in ("active", "stalled", "planning") or goal_moves.planned_only(goal)):
            return
        if goal.get("plan_task_id"):
            return
        await revise(goal, who, text, plan_again=plan_again, load=load, tasks=tasks, events=events, issues_of=issues_of)

    return apply
