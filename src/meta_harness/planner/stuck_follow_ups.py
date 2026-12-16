# Created by the meta-harness in run t-985626e1477c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The follow-up issues Muxxy filed that sit before their project's pick-up status, for a person to move or close.

A review's follow-ups are filed as issues (follow_ups.py) and moved to the project's pick-up status. When that move
failed, or a person moved the issue back, the issue stays where the tracker put it and no goal takes it in. Some of
these are done or out of date, so nothing moves on its own: a person picks which to keep.

    GET  /v1/trackers/stuck-follow-ups                  the open ones outside their project's pick-up status
    POST /v1/trackers/stuck-follow-ups/{ref}/ready      move one to the pick-up status (`make_ready`)
    POST /v1/trackers/stuck-follow-ups/{ref}/close      close one as work that will not be done (`close_unplanned`)

An issue in a project with no pick-up status is left out: it has no status to move to. Only an issue with a
follow-up filing (planner.filing, key `follow-ups:`) can be moved or closed here.
"""

import asyncio
import logging
from typing import Any, Callable

from fastapi import Depends, FastAPI

from meta_harness import db, errors, inbound
from meta_harness.trackers.base import MOVED, THERE, TrackerError

log = logging.getLogger("meta_harness.planner")

# How many issues are read from the tracker at once.
READS_AT_ONCE = 8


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
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT 1 FROM planner.filing WHERE key LIKE 'follow-ups:%%' AND ref = %s LIMIT 1", (ref,)
        ).fetchone()
    return row is not None


async def stuck(tracker: Any) -> dict:
    """The open follow-up issues that wait before their pick-up status. `unread` counts the issues the tracker
    would not answer for, which the list may be missing."""
    filed = await asyncio.to_thread(_filings)
    gate = asyncio.Semaphore(READS_AT_ONCE)
    unread: list[str] = []

    async def one(row: dict) -> dict | None:
        async with gate:
            try:
                issue = await tracker.read(row["ref"])
            except (TrackerError, ValueError, KeyError) as err:
                log.warning("could not read the follow-up issue %s: %s", row["ref"], err, extra={"problem": "outside"})
                unread.append(row["ref"])
                return None
        # `awaits_status` is empty for an issue in its pick-up status, and for a project that names none.
        if issue.state != "open" or not issue.awaits_status:
            return None
        url = tracker.url(issue.ref) if hasattr(tracker, "url") else None
        return {
            "ref": issue.ref,
            "title": issue.title,
            "url": url,
            "status": issue.status,
            "filed_at": row["filed_at"],
            "pickup_status": issue.awaits_status,
        }

    answers = await asyncio.gather(*(one(row) for row in filed))
    return {"issues": [answer for answer in answers if answer], "unread": len(unread)}


async def _known(ref: str) -> None:
    inbound.found(await asyncio.to_thread(_filed, ref) or None, "follow-up issue")


async def move(tracker: Any, ref: str) -> dict:
    """Moves the issue to its project's pick-up status.

    Raises:
        errors.OutsideError: The tracker refused, saying why.
        errors.SettingError: The project has no pick-up status.
    """
    await _known(ref)
    try:
        ready = await tracker.make_ready(ref)
    except (TrackerError, ValueError) as err:
        raise errors.OutsideError(f"{ref} did not move: {err}") from err
    if ready.outcome in (MOVED, THERE):
        return {"ref": ref, "moved": ready.outcome == MOVED}
    raise errors.SettingError(ready.said or f"{ref} has no pick-up status to move to.")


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

    @app.get("/v1/trackers/stuck-follow-ups")
    async def stuck_follow_ups(who: str = Depends(operator)) -> dict:
        """The open follow-up issues outside their project's pick-up status."""
        return await stuck(tracker)

    @app.post("/v1/trackers/stuck-follow-ups/{ref:path}/ready")
    async def make_ready(ref: str, who: str = Depends(operator)) -> dict:
        """Moves one to its pick-up status. 502 with the tracker's reason when it refuses."""
        return await move(tracker, ref)

    @app.post("/v1/trackers/stuck-follow-ups/{ref:path}/close")
    async def close_unplanned(ref: str, who: str = Depends(operator)) -> dict:
        """Closes one as work that will not be done. 502 with the tracker's reason when it refuses."""
        return await close(tracker, ref)
