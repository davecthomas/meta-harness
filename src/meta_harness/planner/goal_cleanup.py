"""Deleting canceled goals, so the lists a person reads hold the goals that matter.

    DELETE /v1/goals?status=canceled   delete the person's own canceled goals; answers their ids
    POST   /v1/goals/restore           {goal_ids}: bring back goals just deleted (the console's Undo)

A deleted goal leaves the goal lists a person reads (store.page_goals, store.search_goals). Its row stays, so its spend still counts on
Performance and the planner's own passes still read it.
"""

import asyncio
from typing import Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel

from meta_harness import db, errors, work
from meta_harness.planner import store


class RestoreIn(BaseModel):
    goal_ids: list[str]


def _delete(who: str) -> list[str]:
    with db.session(work.current(), autocommit=True) as conn:
        return store.delete_canceled(conn, who)


def _restore(who: str, goal_ids: list[str]) -> list[str]:
    with db.session(work.current(), autocommit=True) as conn:
        return store.restore(conn, who, goal_ids)


def register(app: FastAPI, operator: Callable[..., str]) -> None:
    """Adds the routes that delete canceled goals and bring them back."""

    @app.delete("/v1/goals")
    async def delete_canceled(status: str, who: str = Depends(operator)) -> dict:
        """Deletes the person's own canceled goals. Only canceled goals are deleted here."""
        if status != "canceled":
            raise errors.YoursToFix("only canceled goals can be deleted: send status=canceled")
        return {"deleted": await asyncio.to_thread(_delete, who)}

    @app.post("/v1/goals/restore")
    async def restore(body: RestoreIn, who: str = Depends(operator)) -> dict:
        """Brings back the person's goals just deleted."""
        return {"restored": await asyncio.to_thread(_restore, who, body.goal_ids)}
