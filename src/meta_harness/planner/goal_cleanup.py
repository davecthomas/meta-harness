"""Deleting canceled goals, so the lists a person reads hold the goals that matter.

    DELETE /v1/goals                   {goal_ids}: delete those of the person's own goals that are canceled;
                                       answers {deleted, left}: the ids deleted, and the reason for each id left
    POST   /v1/goals/restore           {goal_ids}: bring back goals just deleted (the console's Undo)

A deleted goal leaves the goal lists a person reads (store.page_goals, store.search_goals). Its row stays, so its spend still counts on
Performance and the planner's own passes still read it.
"""

import asyncio
from typing import Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel

from meta_harness import spoken
from meta_harness import db, work
from meta_harness.planner import store


class RestoreIn(BaseModel):
    goal_ids: list[str]


class DeleteIn(BaseModel):
    goal_ids: list[str]


def _delete(who: str, goal_ids: list[str]) -> tuple[list[str], dict[str, str]]:
    with db.session(work.current(), autocommit=True) as conn:
        return store.delete_canceled(conn, who, goal_ids)


def _restore(who: str, goal_ids: list[str]) -> list[str]:
    with db.session(work.current(), autocommit=True) as conn:
        return store.restore(conn, who, goal_ids)


DELETE_UNSPOKEN = spoken.Unspoken(
    "Goals are picked by a list of ids, which no one says. Delete canceled goals from the Goals page."
)

RESTORE_UNSPOKEN = spoken.Unspoken(
    "Goals are picked by a list of ids, which no one says. Use Undo the delete on the Goals page."
)


def register(app: FastAPI, operator: Callable[..., str]) -> None:
    """Adds the routes that delete canceled goals and bring them back."""

    @app.delete("/v1/goals", openapi_extra=spoken.route(DELETE_UNSPOKEN))
    async def delete_canceled(body: DeleteIn, who: str = Depends(operator)) -> dict:
        """Deletes those of the given goals that are canceled and the person's own, and names each id it left."""
        deleted, left = await asyncio.to_thread(_delete, who, list(dict.fromkeys(body.goal_ids)))
        return {"deleted": deleted, "left": left}

    @app.post("/v1/goals/restore", openapi_extra=spoken.route(RESTORE_UNSPOKEN))
    async def restore(body: RestoreIn, who: str = Depends(operator)) -> dict:
        """Brings back the person's goals just deleted."""
        return {"restored": await asyncio.to_thread(_restore, who, body.goal_ids)}
