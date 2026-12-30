# Created by the meta-harness in run t-985626e1477c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The follow-up issues Muxxy filed that sit before their project's pick-up status, for a person to move or close.

A review's follow-ups are filed as issues (follow_ups.py) and moved to the project's pick-up status. When that move
failed, or a person moved the issue back, the issue stays where the tracker put it and no goal takes it in. Some of
these are done or out of date, so a person picks which to keep. A move that failed is on the retry list too
(filings.recheck), and a press here goes through the same move, so the list and Needs you follow it.

    GET  /v1/trackers/stuck-follow-ups                  the open ones outside their project's pick-up status
    POST /v1/trackers/stuck-follow-ups/{ref}/ready      move one to the pick-up status (filings.move)
    POST /v1/trackers/stuck-follow-ups/{ref}/close      close one as work that will not be done (`close_unplanned`)

An issue in a project with no pick-up status is left out: it has no status to move to. Only an issue with a
follow-up filing (planner.filing, key `follow-ups:`) can be moved or closed here.
"""

from meta_harness import spoken
import asyncio
import logging
from typing import Any, Callable

from fastapi import Depends, FastAPI

from meta_harness import db, errors, inbound
from meta_harness.planner import filings, store
from meta_harness.trackers.base import MOVED, NOT_CHOSEN, THERE, TrackerError, read_each

log = logging.getLogger("meta_harness.planner")


def _filings() -> list[dict]:
    """Each follow-up issue Muxxy filed, oldest first."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT DISTINCT ON (ref) ref, filed_at FROM planner.filing "
            "WHERE key LIKE 'follow-ups:%%' AND ref IS NOT NULL ORDER BY ref, filed_at"
        ).fetchall()
    found = [{"ref": ref, "filed_at": at.isoformat() if at else None} for ref, at in rows]
    return sorted(found, key=lambda row: row["filed_at"] or "")


def _filed(ref: str) -> bool:
    """Whether whoever is asking reads a follow-up filing for ref and may change it: a filing of a goal they may only
    read is refused with who can move or close it (store.get_to_change)."""
    with db.session(autocommit=True) as conn:
        goals = [
            goal_id
            for (goal_id,) in conn.execute(
                "SELECT DISTINCT goal_id FROM planner.filing WHERE key LIKE 'follow-ups:%%' AND ref = %s", (ref,)
            ).fetchall()
        ]
        for goal_id in goals:
            if goal_id:
                store.get_to_change(conn, goal_id)
    return bool(goals)


async def stuck(tracker: Any) -> dict:
    """The open follow-up issues that wait before their pick-up status. `unread` counts the issues the tracker
    would not answer for, which the list may be missing."""
    filed = await asyncio.to_thread(_filings)
    read = await read_each(tracker.read, [row["ref"] for row in filed])
    issues: list[dict] = []
    unread = 0
    for row in filed:
        issue = read[row["ref"]]
        if isinstance(issue, str):
            log.warning("could not read the follow-up issue %s: %s", row["ref"], issue, extra={"problem": "outside"})
            unread += 1
            continue
        # `awaits_status` is empty for an issue in its pick-up status, and for a tracker with no statuses. A project
        # that names none has no status to move to: Needs you asks a sysadmin to choose one (ready.pickup).
        if issue.state != "open" or not issue.awaits_status or issue.awaits_status == NOT_CHOSEN:
            continue
        url = tracker.url(issue.ref) if hasattr(tracker, "url") else None
        issues.append(
            {
                "ref": issue.ref,
                "title": issue.title,
                "url": url,
                "status": issue.status,
                "filed_at": row["filed_at"],
                "pickup_status": issue.awaits_status,
            }
        )
    return {"issues": issues, "unread": unread}


async def _known(ref: str) -> None:
    inbound.found(await asyncio.to_thread(_filed, ref) or None, "follow-up issue")


async def move(tracker: Any, ref: str) -> dict:
    """Moves the issue to its project's pick-up status, through the one move (filings.move), which records what
    became of it on the retry list: one that moved leaves Needs you at once, and one the tracker refused is tried
    again.

    Raises:
        errors.OutsideError: The tracker refused, saying why.
        errors.SettingError: The project has no pick-up status.
    """
    await _known(ref)
    tried = await filings.move(tracker, ref, filings.UNKNOWN)
    if tried.state == filings.REFUSED:
        raise errors.OutsideError(f"{ref} did not move: {tried.error}") from tried.error
    if tried.error is not None:
        raise tried.error
    if tried.ready is None:
        raise errors.Fault(f"{ref} did not move: {tried.reason}")
    if tried.ready.outcome in (MOVED, THERE):
        return {"ref": ref, "moved": tried.ready.outcome == MOVED}
    raise errors.SettingError(tried.ready.said or f"{ref} has no pick-up status to move to.")


async def close(tracker: Any, ref: str) -> dict:
    """Closes the issue as work that will not be done.

    Raises:
        errors.OutsideError: The tracker refused, saying why.
    """
    await _known(ref)
    try:
        closed = await tracker.close_unplanned(ref)
    except (TrackerError, ValueError) as err:
        raise errors.OutsideError(f"{ref} did not close: {err}") from err
    return {"ref": ref, "closed": closed}


def register(app: FastAPI, operator: Callable[..., str], tracker: Any) -> None:
    """Adds the routes."""

    @app.get(
        "/v1/trackers/stuck-follow-ups",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the open follow-up issues that sit outside their project's pick-up status.",
                (
                    "which follow-ups are stuck",
                    "list the stuck follow-ups",
                    "show stuck follow-up issues",
                ),
            )
        ),
    )
    async def stuck_follow_ups(who: str = Depends(operator)) -> dict:
        """The open follow-up issues outside their project's pick-up status."""
        return await stuck(tracker)

    @app.post(
        "/v1/trackers/stuck-follow-ups/{ref:path}/ready",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It takes an issue ref with a path in it, and the Tasks page's stuck follow-ups list has the button."
            )
        ),
    )
    async def make_ready(ref: str, who: str = Depends(operator)) -> dict:
        """Moves one to its pick-up status. 502 with the tracker's reason when it refuses."""
        return await move(tracker, ref)

    @app.post(
        "/v1/trackers/stuck-follow-ups/{ref:path}/close",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It takes an issue ref with a path in it, and the Tasks page's stuck follow-ups list has the button."
            )
        ),
    )
    async def close_unplanned(ref: str, who: str = Depends(operator)) -> dict:
        """Closes one as work that will not be done. 502 with the tracker's reason when it refuses."""
        return await close(tracker, ref)
