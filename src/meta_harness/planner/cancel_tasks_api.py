"""A sysadmin cancels the tasks of another person's goal on Muxxy's own repo.

    POST /v1/goals/{goal_id}/cancel-tasks    {reason}

A sysadmin's Stop pauses a goal, and lets each review, check and merge in progress end. A merge to Muxxy's own repo
deploys, so there the sysadmin may end the work too: the goal stops as at a Stop, with the reason its owner reads
(goal_moves.stop), and every task of it that has not ended is canceled, one ready to merge included. Each pull request
stays open, and the goal stays its owner's, who may resume it. goal_moves.may_cancel_tasks says for whom and when.
"""

from meta_harness import spoken
import asyncio
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import errors
from meta_harness.events.client import Events
from meta_harness.planner import goal_moves, goal_types, sweep
from meta_harness.tasks.client import TaskClient

log = logging.getLogger("meta_harness.planner")

# Why each task says it ended. The reason the sysadmin wrote is the owner's to read, on the goal: a task's own is
# written to its issue too, which may be public.
CANCELED = "the Muxxy sysadmin stopped its goal and canceled its tasks"


class ReasonIn(BaseModel):
    # Why, in the sysadmin's own words: the goal's owner reads it.
    reason: str = Field(default="", max_length=goal_moves.MAX_STOP_REASON)


class NotAllCanceled(errors.OutsideError):
    """The task service did not take every cancel. The goal is stopped, and a second press cancels the rest."""


def register(
    app: FastAPI,
    operator: Callable[..., str],
    events: Events,
    tasks: TaskClient,
    lock: Callable[[str], AbstractAsyncContextManager[Any]],
) -> None:
    """Adds the route. lock: the goal's sweep lock, so a sweep in progress makes no task after these are ended."""

    @app.post(
        "/v1/goals/{goal_id}/cancel-tasks",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Stops the goal and cancels every task of it that has not ended, for the reason you give.",
                (
                    "stop {goal} and cancel its tasks",
                    "cancel all the tasks of {goal}",
                    "end every task on {goal}",
                ),
                takes={"goal_id": spoken.Input.goal(), "reason": spoken.Input.words()},
            )
        ),
    )
    async def cancel_tasks(goal_id: str, body: ReasonIn, who: str = Depends(operator)) -> dict:
        """Stops the goal for the reason given and cancels every task of it that has not ended. Answers the goal, with
        `tasks`: the ids canceled and stopping."""
        goal = await asyncio.to_thread(goal_moves.stop, events, goal_id, who, body.reason, True)
        # Another person's tasks: read and canceled as the deployment's own work, as the goal was paused.
        with goal_moves.FOR_OWNER.run():
            async with lock(goal_id):
                done = await sweep.cancel_goal_tasks(goal, tasks, who, CANCELED, goal_moves.on_stop, "paused")
        if done["errors"]:
            raise NotAllCanceled(
                f"the goal is stopped, and not every task could be canceled ({'; '.join(done['errors'])}).",
                "Cancel its tasks again in a minute",
            )
        return {**goal_types.as_served(goal), "tasks": done}
