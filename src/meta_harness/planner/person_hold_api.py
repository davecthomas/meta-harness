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
again. The intake plans only issues with no hold, so the hold lifts before the run starts, and with it the hold of
each issue that waits on this one (plan_holds.lift). When saving the change fails, or no planning run that plans the
issue is under way afterwards (plan_holds.in_run), every hold that lifted is put back (plan_holds.restore), so its
owner keeps each reason and the button. A run another intake started before the press plans other issues, and leaves
this one held. An issue_released event is sent for each hold that stays lifted, once that is known.
"""

from collections.abc import Awaitable, Callable
from meta_harness import spoken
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
    link_changes,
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

    def held_here(goal_id: str, ref: str) -> dict | None:
        """The issue's link when the goal holds it for a kind Plan again lifts; None otherwise."""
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
        return link if held else None

    def lift_person(goal_id: str, ref: str, who: str) -> bool:
        changed: list[link_changes.Change] = []
        with db.session(autocommit=True) as conn:
            lifted = issue_repo.lift_person_hold(conn, goal_id, ref, changed)
        link_changes.record(events, changed, who)
        return lifted

    def lift_problem(goal_id: str, ref: str) -> list[plan_holds.Lifted]:
        with db.session(autocommit=True) as conn:
            return plan_holds.lift(conn, goal_id, ref)

    def settle(goal_id: str, ref: str, lifted: list[plan_holds.Lifted], who: str, failed: bool) -> bool:
        """Puts back the plan problem holds Plan again lifted, unless the planning run now under way was given the
        issue. A hold whose own issue that run was given stays lifted. Then says which stayed lifted and which are
        back, one event for each. Returns whether the issue's own hold is back."""
        changed: list[link_changes.Change] = []
        with db.session(autocommit=True) as conn:
            if failed:
                back = plan_holds.restore(conn, goal_id, lifted, changed)
            elif plan_holds.in_run(conn, goal_id, ref):
                back = []
            else:
                left = [hold for hold in lifted if not plan_holds.in_run(conn, goal_id, hold.ref)]
                back = plan_holds.restore(conn, goal_id, left, changed)
        plan_holds.record(events, goal_id, [hold for hold in lifted if hold.ref not in back], who)
        link_changes.record(events, changed, who)
        return ref in back

    async def plan_held(goal_id: str, ref: str, lifted: list[plan_holds.Lifted], who: str) -> tuple[list[str], bool]:
        """Plans an issue held for its plan's problem again, through a saved change. lifted: the holds lifted for it.
        Returns why no planning run started, and whether its hold was put back. A failed save or start puts the holds
        back too, then raises."""
        try:
            asked = await asyncio.to_thread(goal_changes.add, goal_id, plan_holds.note(ref), who, events)
            said = await apply_change(goal_id, who, asked["text"])
        except Exception:
            await asyncio.to_thread(settle, goal_id, ref, lifted, who, True)
            raise
        restored = await asyncio.to_thread(settle, goal_id, ref, lifted, who, bool(said))
        return ([*said, plan_holds.kept(ref)] if restored else said), restored

    @app.post(
        "/v1/goals/{goal_id}/issues/{ref:path}/plan-again",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It takes an issue ref with a path in it, and the goal page's Plan again button on a held issue does it."
            )
        ),
    )
    async def plan_issue_again(goal_id: str, ref: str, who: str = Depends(operator)) -> dict:
        """Lift the hold of an issue left for a person and plan the goal again. 404 for a goal or issue that is
        not there, 409 for an issue not held for a person in this goal, a goal that has ended, or one that
        cannot be planned again now. Answers the refs lifted and, when no planning run started, why."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        if goal["status"] in goal_changes.CLOSED:
            raise errors.NotNow(
                f"this goal is {goal['status']}, so nothing in it can be planned again. Reopen it first"
            )
        link = await asyncio.to_thread(held_here, goal_id, ref)
        if not link:
            raise errors.NotNow(
                f"{ref} is not waiting for a person in this goal. Reload the page to see where it stands"
            )
        watching = goal_types.takes_in(goal)
        if not (watching or plan_pass.planning(goal) or goal_moves.replannable(goal)):
            raise errors.NotNow(
                f"this goal is {goal['status']}, so it cannot be planned again now. Reload the page to see what it can do"
            )
        lifted: list[plan_holds.Lifted] = []
        if link["held_kind"] == plan_holds.HOLD:
            lifted = await asyncio.to_thread(lift_problem, goal_id, ref)
            freed = bool(lifted)
        else:
            freed = await asyncio.to_thread(lift_person, goal_id, ref, who)
        if not freed:
            raise errors.NotNow(
                f"{ref} is not waiting for a person in this goal. Reload the page to see where it stands"
            )
        said: list[str] = []
        restored = False
        if lifted:
            said, restored = await plan_held(goal_id, ref, lifted, who)
        elif watching:
            await plan_again(goal_id, who)
        else:
            asked = await asyncio.to_thread(goal_changes.add, goal_id, note(ref), who, events)
            said = await apply_change(goal_id, who, asked["text"])
        if said:
            log.warning(
                "goal %s: %s was freed to plan again, but no planning run started: %s",
                goal_id,
                ref,
                " ".join(said),
                extra={"problem": "work"},
            )
        return {"ref": ref, "lifted": not restored, **({"said": said} if said else {})}
