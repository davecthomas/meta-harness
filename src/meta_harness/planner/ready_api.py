"""The route that answers for issues in another status than their project asks for (ready.py).

    POST /v1/goals/{id}/issues/statuses   {include: [ref], leave_out: [ref]}: which of them the goal takes in

Registered by the planner service's create_app, which hands over what the routes share with the rest.
"""

import asyncio
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from meta_harness import passes
from meta_harness import db
from meta_harness.planner import plans, ready, store

MAX_REFS = 500


class StatusesIn(BaseModel):
    include: list[str] = Field(default_factory=list, max_length=MAX_REFS)
    leave_out: list[str] = Field(default_factory=list, max_length=MAX_REFS)


def waits_to_plan(goal: dict) -> bool:
    """Whether the goal's first planning run has not started, so it starts once its issues are chosen."""
    if goal["status"] != "planning" or goal.get("plan_task_id"):
        return False
    with db.connect(autocommit=True) as conn:
        return plans.latest(conn, goal["id"]) is None


def register(
    app: FastAPI,
    operator: Callable[..., Any],
    load: Callable[[str], dict],
    events: Any,
    plan: Callable[[dict, str], Any],
    swept: Callable[[dict], Any],
) -> None:
    """Adds the route. plan(goal, who) starts a planning goal's planning task. swept(goal) sweeps an active
    goal at once, so an issue included now starts now."""

    @app.post("/v1/goals/{goal_id}/issues/statuses")
    async def choose(goal_id: str, body: StatusesIn, who: str = Depends(operator)) -> dict:
        """Record which issues the goal takes in whatever their status, and which it goes on without. A goal
        that waits for this to be planned is planned now. Leaving every one out is an answer too."""
        goal = load(goal_id)
        if goal["status"] in ("met", "canceled"):
            raise HTTPException(status_code=409, detail=f"the goal is {goal['status']}: reopen it first")
        choices = {ref: ready.INCLUDE for ref in body.include}
        if any(ref in choices for ref in body.leave_out):
            raise HTTPException(status_code=422, detail="an issue is either included or left out: choose one for each")
        choices |= {ref: ready.LEAVE_OUT for ref in body.leave_out}
        if not choices:
            raise HTTPException(status_code=422, detail="choose to include or leave out at least one issue")

        def save() -> None:
            with db.connect(autocommit=True) as conn:
                store.choose_statuses(conn, goal_id, choices)

        try:
            await asyncio.to_thread(save)
        except store.GoalError as err:
            raise HTTPException(status_code=409, detail=str(err)) from err
        events.emit(
            "issue_statuses_chosen",
            {"goal_id": goal_id, "included": body.include, "left_out": body.leave_out},
            actor=who,
            tags={"goal_id": goal_id},
        )
        planned = True
        if await asyncio.to_thread(waits_to_plan, goal):
            planned = await plan(goal, who)
        elif goal["status"] == "active":
            passes.once("sweep of one goal", swept(goal))
        # planned: false when no open issue is left to plan over, so the goal went back to not started.
        return {"goal_id": goal_id, "included": body.include, "left_out": body.leave_out, "planned": planned}
