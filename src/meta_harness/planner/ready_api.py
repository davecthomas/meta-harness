"""The route that answers for issues in another status than their project asks for (ready.py).

    POST /v1/goals/{id}/issues/statuses   {include: [ref], leave_out: [ref]}: which of them the goal takes in.
        An included one is moved to its pick-up status first (ready.move_in); one that did not move waits, and
        not_moved says why.

Registered by the planner service's create_app, which hands over what the routes share with the rest.
"""

from meta_harness import errors
import asyncio
from typing import Any, Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import passes, spoken
from meta_harness import access_levels, db
from meta_harness.planner import plan_pass, ready, store
from meta_harness.planner.sweep import goal_tracker
from meta_harness.trackers.base import TrackerError

MAX_REFS = 500


class StatusesIn(BaseModel):
    include: list[str] = Field(default_factory=list, max_length=MAX_REFS)
    leave_out: list[str] = Field(default_factory=list, max_length=MAX_REFS)


def waits_to_plan(goal: dict) -> bool:
    """Whether the goal's first planning run has not started, so it starts once its issues are chosen."""
    return plan_pass.first_run_missing(goal)


def register(
    app: FastAPI,
    operator: Callable[..., Any],
    load: store.Load,
    events: Any,
    plan: Callable[[dict, str], Any],
    swept: Callable[[dict], Any],
    tracker: Any,
) -> None:
    """Adds the route. plan(goal, who) starts a planning goal's planning task. swept(goal) sweeps an active
    goal at once, so an issue included now starts now. tracker: the trackers, which move an included issue."""

    @app.post(
        "/v1/goals/{goal_id}/issues/statuses",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It takes lists of issues to include and to leave out. Choose them with the Include and Leave out buttons on the Work tab of the Goal page."
            )
        ),
    )
    async def choose(goal_id: str, body: StatusesIn, who: str = Depends(operator)) -> dict:
        """Move each included issue to its pick-up status, so the goal takes it in as any issue that is ready, and
        record which ones the goal goes on without. A goal that waits for this to be planned is planned now.
        Leaving every one out is an answer too. An included issue that did not move still waits, and not_moved
        says why, for the person who pressed Include."""
        goal = load(goal_id, access_levels.CHANGE)
        if goal["status"] in ("met", "canceled"):
            raise errors.NotNow(f"the goal is {goal['status']}: reopen it first")
        if set(body.include) & set(body.leave_out):
            raise errors.YoursToFix("an issue is either included or left out: choose one for each")
        if not body.include and not body.leave_out:
            raise errors.YoursToFix("choose to include or leave out at least one issue")

        def waiting() -> set[str]:
            with db.session(autocommit=True) as conn:
                return {link["ref"] for link in store.links(conn, goal_id) if ready.waiting(link)}

        # All of them wait now, or none is moved or saved.
        if gone := [ref for ref in [*body.include, *body.leave_out] if ref not in await asyncio.to_thread(waiting)]:
            raise store.GoalError(
                f"{gone[0]} no longer waits for a status in this goal. Reload the page and choose again"
            )
        source = goal_tracker(tracker, goal)
        included: list[str] = []
        not_moved: list[dict[str, str]] = []
        for ref in body.include:
            try:
                found = await ready.move_in(source, ref)
            except (TrackerError, ValueError) as err:
                not_moved.append({"ref": ref, "reason": str(err)})
                continue
            included.append(ref)
            await asyncio.to_thread(_in_status, ref, goal_id, found)

        def save() -> None:
            with db.session(autocommit=True) as conn:
                store.choose_statuses(conn, goal_id, {ref: ready.LEAVE_OUT for ref in body.leave_out})

        if body.leave_out:
            await asyncio.to_thread(save)
        events.emit(
            "issue_statuses_chosen",
            {"goal_id": goal_id, "included": included, "left_out": body.leave_out},
            actor=who,
            tags={"goal_id": goal_id},
        )
        planned = True
        if await asyncio.to_thread(waits_to_plan, goal):
            planned = await plan(goal, who)
        elif goal["status"] == "active":
            passes.once("sweep of one goal", swept(goal))
        # planned: false when no open issue is left to plan over, so the goal went back to not started.
        return {
            "goal_id": goal_id,
            "included": included,
            "left_out": body.leave_out,
            "planned": planned,
            "not_moved": not_moved,
        }


def _in_status(ref: str, goal_id: str, found: Any) -> None:
    """Record that the goal's issue is in its pick-up status now, so it waits for nothing (ready.move_in)."""
    with db.session(autocommit=True) as conn:
        store.set_link_status(conn, ref, goal_id, found.status or None, None)
