# Created by the meta-harness in run t-5b6f3a5d5b42:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What a saved goal change does to the plan.

A change revises the plan the way Plan again with a note does, by the goal's state:

    planning, no run drafting   start a revising run now, with the change as its note
    planning, a run drafting    start none: the change waits for that run's plan to be saved
    active or stalled           the goal goes back to planning, then a revising run starts; running tasks go on
    paused with its plan only   the goal goes back to planning, then a revising run starts; approving the revised
                                plan pauses the goal again, and Build this plan builds that plan

Any other goal (paused before it started, over budget) only keeps the change. The run spends from the goal's
planning budget, as Plan again does.

A goal that only planned once stayed paused while its revising run drafted. The plan that run saved could not be
approved, since only a planning goal's plan can be, and Build this plan then built the plan from before the
change. `newer_plan` finds a goal left that way, and the planner sends it back to planning too.
"""

import asyncio
from datetime import datetime
from typing import Any, Awaitable, Callable

import psycopg

from meta_harness import errors
from meta_harness.planner import goal_moves, plan_review, planning, plans
from meta_harness.tasks.client import TaskClient

# The refusals of a start that a person reads as why no run started: the change they asked for stays saved. A
# Fault is Muxxy's own, and is raised.
REFUSED = (errors.YoursToFix, errors.SettingError, errors.OutsideError)
# What Build this plan says when it finds a plan newer than the one approved, and sends the goal to planning.
NEWER_PLAN = (
    "The plan changed after you approved it, so Muxxy built nothing. Approve the new version on the Plan tab, "
    "then build it."
)


def unstarted(why: str) -> str:
    """What a route says when the change it saved started no planning run: why not, and that the change waits."""
    return (
        f"Muxxy saved the change, but no planning run started: {why.rstrip('. ')}. The next planning run includes it."
    )


def under_way(goal: dict) -> bool:
    """Whether a revising run sends the goal back to planning first: it works under its approved plan, or it only
    planned and waits for Build this plan (goal_moves.planned_only)."""
    return goal["status"] in ("active", "stalled") or goal_moves.planned_only(goal)


def newer_plan(conn: psycopg.Connection, goal: dict) -> bool:
    """Whether a goal that only planned has a plan newer than the one it approved: a run drafting one, or a
    version saved after the approval. Nobody can approve that plan while the goal is paused, so it goes back to
    planning (plan_again) before Build this plan may build anything."""
    if not goal_moves.planned_only(goal):
        return False
    if goal.get("plan_task_id"):
        return True
    latest = plans.latest(conn, goal["id"])
    return latest is not None and datetime.fromisoformat(latest["created_at"]) > datetime.fromisoformat(
        goal["plan_approved_at"]
    )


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
) -> list[str]:
    """The steps Plan again and a saved change share: a goal under way goes back to planning, before_start runs
    (it may refuse), and the revising run starts, held to what planning may spend without asking when Muxxy
    asks. If the run does not start, the goal goes back to the state it left: to work under the plan it has, or
    to waiting for Build this plan. A goal in planning whose old plan stands gets no run of its own (plan_pass).

    note: the change the run is for, saved on the goal (goal_changes.add) before the run starts; None for Plan
    again with no note. A start refused once before_start is done raises nothing when a change was saved: the
    change stays, and the answer is why no run started, for the route to say. A resend of that change saves
    nothing twice. Returns no lines when the run started, or when no change was saved and nothing failed."""
    goal_id = goal["id"]
    moved = under_way(goal) and bool(goal.get("plan_approved_at"))
    if under_way(goal):
        goal = await plan_again(goal_id, who)
    ready = False
    try:
        if before_start:
            await before_start()
        ready = True
        await planning.start(
            goal, tasks, events, who, note=note, issues=await issues_of(goal), unasked=who == plan_review.PLANNER
        )
    except Exception as err:
        if moved and not (await asyncio.to_thread(load, goal_id)).get("plan_task_id"):
            await plan_again(goal_id, who, back=True)
        if ready and note and isinstance(err, REFUSED):
            return [unstarted(str(err))]
        raise
    return []


def applier(
    load: Callable[[str], dict],
    plan_again: Callable[..., Awaitable[dict]],
    issues_of: Callable[[dict], Awaitable[list]],
    tasks: TaskClient,
    events: Any,
) -> Callable[[str, str, str], Awaitable[list[str]]]:
    """Returns apply(goal_id, who, text), which starts the revising run a saved change asks for, when one is due,
    and returns why no run started when its start was refused (revise). plan_again(goal_id, who, back=False) is
    the planner's move of a goal under way, or of one that only planned, back to planning."""

    async def apply(goal_id: str, who: str, text: str) -> list[str]:
        goal = await asyncio.to_thread(load, goal_id)
        if not (goal["status"] == "planning" or under_way(goal)):
            return []
        if goal.get("plan_task_id"):
            return []
        return await revise(
            goal, who, text, plan_again=plan_again, load=load, tasks=tasks, events=events, issues_of=issues_of
        )

    return apply
