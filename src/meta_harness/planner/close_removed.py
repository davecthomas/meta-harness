"""Closing an issue removed from a goal, as work that will not be done.

Remove from goal let the issue go and left it open in its tracker, so the person closed it there by hand. The
Remove dialog now offers to close it too. Each tracker closes it its own way (`close_unplanned`): not planned on
GitHub, and in Jira the project's "When closing without doing it" status. The issue first gets a comment saying
who removed it from which goal.

    POST /v1/goals/{id}/issues/{ref}/close    close an issue the goal held and let go; 409 for one it still holds

Only an issue the goal removed can be closed here: one it still holds is its work, and is removed first.
"""

import asyncio
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException

from meta_harness import db, outbound
from meta_harness.planner import store
from meta_harness.run_service.provenance import COMMENT, Provenance
from meta_harness.trackers.base import TrackerError


def reason(who: str, goal: dict) -> str:
    """Why the issue closed, in its closing comment."""
    return f"Closed as won't do: {who} removed this issue from the goal {goal.get('title') or goal['id']}."


def _link(ref: str) -> dict | None:
    with db.connect(autocommit=True) as conn:
        return store.link(conn, ref)


def _closed(ref: str) -> None:
    with db.connect(autocommit=True) as conn:
        store.set_link_state(conn, ref, "closed")


def register(app: FastAPI, operator: Callable[..., str], load: Callable[[str], dict], tracker: Any) -> None:
    """Adds the route that closes an issue removed from a goal."""
    from meta_harness.planner.sweep import goal_tracker

    @app.post("/v1/goals/{goal_id}/issues/{ref:path}/close")
    async def close_removed(goal_id: str, ref: str, who: str = Depends(operator)) -> dict:
        """Close, as won't do, an issue the goal removed. Answers whether the issue changed: false when it was
        closed already. 404 for an issue the goal never held, 409 for one it still holds, 502 when the tracker
        would not close it, saying why."""
        goal = await asyncio.to_thread(load, goal_id)
        link = await asyncio.to_thread(_link, ref)
        if link is None or link["goal_id"] != goal_id:
            raise HTTPException(
                status_code=404,
                detail=f"{ref} was never one of this goal's issues. Reload the page to see the issues it has",
            )
        if not link.get("dropped"):
            raise HTTPException(
                status_code=409,
                detail=f"{ref} is still one of this goal's issues. Remove it from the goal, then close it",
            )
        found = goal_tracker(tracker, goal)
        try:
            text = await outbound.for_tracker(
                reason(who, goal), ref, outbound.COMMENT, outbound.FIXED, provenance=Provenance(COMMENT, goal=goal_id)
            )
            post = getattr(found, "post", None)
            if post is None:
                await found.comment(ref, text)
            else:
                await post(ref, text, progress=False)
            changed = await found.close_unplanned(ref)
        except (TrackerError, ValueError) as err:
            raise HTTPException(
                status_code=502,
                detail=f"{ref} was removed from the goal but is still open: {err}",
            ) from err
        await asyncio.to_thread(_closed, ref)
        return {"ref": ref, "closed": changed}
