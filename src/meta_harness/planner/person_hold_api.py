# Created by the meta-harness in run t-91252669fd45:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A person's Plan again on one issue held for a step only a person can take.

    POST /v1/goals/{id}/issues/{ref}/plan-again    lift the issue's person hold and plan the goal again

The plan left the issue for a person (person_steps.py). Its Done button closes it as done. This is the other
answer: the person says the plan was wrong, or the step no longer stands, so the issue is free to be planned
again. It lifts that one hold (issue_repo.lift_person_hold), then plans the goal again the way each kind of goal
does. A goal that plans its own issues goes back to planning, with the lifted issue named in the change the
planning run reads (goal_changes_apply). A watching goal runs its intake again, as the goal's own Plan again does
(intake.again). An issue that is not held for a person in this goal, and a goal that has ended, are refused.

An issue a watching goal's intake could not plan (plan_holds.py) offers the same button. Its hold lifts, and the
goal's planning run starts with the issue named in the change it reads (goal_changes_apply), which runs the intake
again.
"""

from collections.abc import Awaitable, Callable
import asyncio
import logging
from typing import Any

from fastapi import Depends, FastAPI

from meta_harness import access_levels, db, errors
from meta_harness.planner import (
    goal_changes,
    goal_moves,
    goal_types,
    issue_repo,
    person_steps,
    plan_holds,
    plan_pass,
    plans,
    splits,
    store,
)

log = logging.getLogger(__name__)


def note(ref: str) -> str:
    """The change the planning run is asked to take in: the issue, free to plan again."""
    return f"Plan again {plans.listed([splits.short(ref)])}, which waited for a person."


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: store.Load,
    events: Any,
    plan_again: Callable[..., Awaitable[dict]],
    apply_change: Callable[[str, str, str], Awaitable[list[str]]],
) -> None:
    """Adds the route. plan_again(goal_id, who) is the planner's move back to planning, or a watching goal's
    intake. apply_change(goal_id, who, text) starts the planning run a saved change asks for and returns why none
    started."""

    def held_here(goal_id: str, ref: str) -> str:
        """The kind of the issue's hold that Plan again lifts; empty when the goal holds it for no such kind."""
        with db.session(autocommit=True) as conn:
            link = store.link(conn, ref)
        held = bool(
            link
            and link["goal_id"] == goal_id
            and link.get("held_kind") in (person_steps.HOLD, plan_holds.HOLD)
            and link["state"] == "open"
            and not link.get("dropped")
            and not link.get("task_id")
            and not link.get("split_into")
        )
        return str(link["held_kind"]) if held and link else ""

    def lift(goal_id: str, ref: str, kind: str) -> bool:
        with db.session(autocommit=True) as conn:
            if kind == plan_holds.HOLD:
                return plan_holds.lift(conn, goal_id, ref)
            return issue_repo.lift_person_hold(conn, goal_id, ref)

    @app.post("/v1/goals/{goal_id}/issues/{ref:path}/plan-again")
    async def plan_issue_again(goal_id: str, ref: str, who: str = Depends(operator)) -> dict:
        """Lift the hold of an issue left for a person and plan the goal again. 404 for a goal or issue that is
        not there, 409 for an issue not held for a person in this goal, a goal that has ended, or one that
        cannot be planned again now. Answers the refs lifted and, when no planning run started, why."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        if goal["status"] in goal_changes.CLOSED:
            raise errors.NotNow(
                f"this goal is {goal['status']}, so nothing in it can be planned again. Reopen it first"
            )
        kind = await asyncio.to_thread(held_here, goal_id, ref)
        if not kind:
            raise errors.NotNow(
                f"{ref} is not waiting for a person in this goal. Reload the page to see where it stands"
            )
        watching = goal_types.takes_in(goal)
        if not (watching or plan_pass.planning(goal) or goal_moves.replannable(goal)):
            raise errors.NotNow(
                f"this goal is {goal['status']}, so it cannot be planned again now. Reload the page to see what it can do"
            )
        if not await asyncio.to_thread(lift, goal_id, ref, kind):
            raise errors.NotNow(
                f"{ref} is not waiting for a person in this goal. Reload the page to see where it stands"
            )
        said: list[str] = []
        if watching and kind == person_steps.HOLD:
            await plan_again(goal_id, who)
        else:
            text = plan_holds.note(ref) if kind == plan_holds.HOLD else note(ref)
            asked = await asyncio.to_thread(goal_changes.add, goal_id, text, who, events)
            said = await apply_change(goal_id, who, asked["text"])
        if said:
            log.warning(
                "goal %s: %s was freed to plan again, but no planning run started: %s",
                goal_id,
                ref,
                " ".join(said),
                extra={"problem": "work"},
            )
        return {"ref": ref, "lifted": True, **({"said": said} if said else {})}
