"""Closing an issue removed from a goal, as work that will not be done.

Remove from goal let the issue go and left it open in its tracker, so the person closed it there by hand. The
Remove dialog now offers to close it too. Each tracker closes it its own way (`close_unplanned`): not planned on
GitHub, and in Jira the project's "When closing without doing it" status. The issue first gets a comment saying
who removed it from which goal (closing.py), and a close the tracker refused is tried again without it.

    POST /v1/goals/{id}/issues/{ref}/close    close an issue the goal held and let go; 409 for one it still holds

Only an issue the goal removed can be closed here: one it still holds is its work, and is removed first. The
exception is an issue the plan left for a person (person_steps.py): its Done button closes it here as done, and
the goal goes on to met once nothing else is left.
"""

from meta_harness import errors
import asyncio
import logging
from functools import partial
from typing import Any, Callable

from fastapi import Depends, FastAPI

from meta_harness import access_levels, db, outbound, spoken
from meta_harness.events.client import Events
from meta_harness.planner import closing, link_changes, own_edits, person_steps, store
from meta_harness.trackers.base import DONE, TrackerError, post_decision
from meta_harness.run_service.provenance import COMMENT, Provenance

log = logging.getLogger(__name__)


def reason(who: str, goal: dict) -> str:
    """Why the issue closed, in its closing comment."""
    return f"Closed as won't do: {who} removed this issue from the goal {goal.get('title') or goal['id']}."


def done(who: str) -> str:
    """Why an issue left for a person closed, in its closing comment."""
    return f"Closed as done: {who} took the step only a person can take."


def _link(ref: str) -> dict | None:
    with db.session(autocommit=True) as conn:
        return store.link(conn, ref)


def _closed(ref: str, events: Events, who: str) -> None:
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        store.set_link_state(conn, ref, "closed", changed)
    link_changes.record(events, changed, who)


async def _step_done(found: Any, ref: str, goal_id: str, who: str, events: Events) -> dict:
    """Close an issue left for a person as done, then say who took the step. Closed first, so a tracker that
    cannot close it leaves no comment saying it did."""
    try:
        closed = await own_edits.move(found, ref, DONE)
    except (TrackerError, ValueError) as err:
        raise errors.OutsideError(f"{ref} is still open: {err}. Close it in its tracker") from err
    if not closed:
        raise errors.OutsideError(f"{ref} could not be closed as done here. Close it in its tracker")
    await asyncio.to_thread(_closed, ref, events, who)
    try:
        text = await outbound.for_tracker(
            done(who), ref, outbound.COMMENT, outbound.FIXED, provenance=Provenance(COMMENT, goal=goal_id)
        )
        await post_decision(found, ref, text)
    # Closed either way: the comment only says who took the step.
    except (TrackerError, ValueError) as err:
        log.warning("closed %s as done but could not say who took the step: %s", ref, err, extra={"problem": "outside"})
    return {"ref": ref, "closed": True}


async def _wont_do(found: Any, link: dict, goal: dict, who: str) -> bool:
    """Close a removed issue as won't do, after the comment that says who removed it (closing.py), so a close
    the tracker refused is tried again without a second comment. Returns whether the issue changed: False when
    it was closed already. Raises OutsideError, the issue still open, when the tracker skipped the comment or
    refused the comment or the close."""
    ref = link["ref"]
    said = reason(who, goal)
    signed = Provenance(COMMENT, goal=goal["id"])
    body = partial(outbound.for_tracker, said, ref, outbound.COMMENT, outbound.FIXED, provenance=signed)
    changed: list[bool] = []

    async def close() -> None:
        changed.append(await found.close_unplanned(ref))

    try:
        took = await closing.close_with_reason(found, link, said, body, close)
    except (TrackerError, ValueError) as err:
        raise errors.OutsideError(f"{ref} was removed from the goal but is still open: {err}") from err
    if not took:
        raise errors.OutsideError(
            f"{ref} left the goal but is still open: its tracker skipped the comment that says why"
        )
    return changed[0]


def register(app: FastAPI, operator: Callable[..., str], load: store.Load, tracker: Any, events: Events) -> None:
    """Adds the route that closes an issue removed from a goal."""
    from meta_harness.planner.sweep import goal_tracker

    @app.post(
        "/v1/goals/{goal_id}/issues/{ref:path}/close",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The issue is in the path, which can't hold free words. Close it with the Close button on a removed issue in the Work tab of the Goal page."
            )
        ),
    )
    async def close_removed(goal_id: str, ref: str, who: str = Depends(operator)) -> dict:
        """Close, as won't do, an issue the goal removed. Answers whether the issue changed: false when it was
        closed already. 404 for an issue the goal never held, 409 for one it still holds, 502 when the tracker
        would not close it, saying why."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        link = await asyncio.to_thread(_link, ref)
        if link is None or link["goal_id"] != goal_id:
            raise errors.NotThere(
                f"{ref} was never one of this goal's issues. Reload the page to see the issues it has"
            )
        stepped = link.get("held_kind") == person_steps.HOLD and not link.get("dropped")
        if not link.get("dropped") and not stepped:
            raise errors.NotNow(f"{ref} is still one of this goal's issues. Remove it from the goal, then close it")
        found = goal_tracker(tracker, goal)
        if stepped and link["state"] != "open":
            return {"ref": ref, "closed": False}
        if stepped:
            return await _step_done(found, ref, goal_id, who, events)
        changed = await _wont_do(found, link, goal, who)
        await asyncio.to_thread(_closed, ref, events, who)
        return {"ref": ref, "closed": changed}
