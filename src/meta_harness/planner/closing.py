"""Closing an issue on the planner's own decision, with a comment that gives the reason.

A sweep closes an issue no merged pull request closes: one whose work main already has (tracker_progress.py), and
a split issue whose parts are all done (splits.py). On GitHub nothing else says why it closed. So the comment that
says why goes first, to every tracker (`trackers.base.post_decision`), and the close only once the tracker took it.
A comment that fails leaves the issue open, and the next sweep tries both again.

A close that fails after the comment was taken is tried again by the next sweep too, alone: the link keeps the
comment (`issue_link.closing_said`), so a tracker that keeps refusing the close never gets the comment twice.
"""

import asyncio
from collections.abc import Awaitable, Callable

from meta_harness import db
from meta_harness.planner import store
from meta_harness.trackers.base import Tracker, TrackerError, post_decision


async def close_with_reason(
    tracker: Tracker,
    link: dict,
    said: str,
    body: Callable[[], Awaitable[str]],
    close: Callable[[], Awaitable[object]],
) -> bool:
    """Posts the comment that says why the issue closes, then closes it. said: the comment's words, which name
    it on the link; body: the text the tracker gets for them, made only when the comment is posted; close: the
    change the comment explains. A comment the tracker took already for this link is not posted again. Returns
    whether the tracker took both: False, with the issue left open and nothing kept, when a router skipped the
    comment.

    Raises:
        TrackerError, ValueError: The tracker refused the comment or the close. When it took the comment and
            refused the close, the link keeps the comment first.
    """
    ref = link["ref"]
    if link.get("closing_said") != said and not await post_decision(tracker, ref, await body()):
        return False
    try:
        await close()
    except (TrackerError, ValueError):
        await asyncio.to_thread(_keep, ref, said)
        raise
    return True


def _keep(ref: str, said: str) -> None:
    with db.session(autocommit=True) as conn:
        store.set_link_closing_said(conn, ref, said)
