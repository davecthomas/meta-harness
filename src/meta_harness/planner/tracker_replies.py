"""Telling an issue's tracker why the meta-harness has not started the issue.

A person hands an issue over where they work: they give it the goal's label, or assign it to the meta-harness's
account. When the issue is then held or refused, nothing in the tracker says so, and the person waits on work
that is not coming. So each sweep comments on each of the goal's open issues that has no task and a reason for
it (`held_reason`, else `refused_reason`), with the reason and what to do. It comments once for each kind of hold
(supervisor/failures.py HOLDS) and once for each reason an issue was refused for. The kind and the reason last given
are kept (`issue_link.replied_hold`, `replied`), so a sweep that finds the same one writes nothing: a new try, a new
time or a new count in the reason of the same hold is no news to the tracker. A comment that failed is tried again by
the next sweep. Every tracker is told, GitHub too: a held issue shows
nothing there either, so the comment is not a progress update and the router does not skip it. The reason is
kept only after the tracker took the comment, and is kept with POSTED. A reason kept without it, by a version
that saved it while the router skipped the comment, is posted once more where the router skips progress.
"""

import asyncio
import logging

from meta_harness import outbound
from meta_harness import db
from meta_harness.planner import person_steps, store
from meta_harness.run_service.provenance import COMMENT, Provenance
from meta_harness.supervisor import failures
from meta_harness.trackers.base import Tracker, TrackerError, post_decision

log = logging.getLogger(__name__)

# Ends the reason kept in issue_link.replied once the comment was posted.
POSTED = "\n[posted]"


def _skips_progress(tracker: Tracker, ref: str) -> bool:
    """Whether the tracker leaves this issue's progress comments out, so an older version's comment was skipped."""
    tells = getattr(tracker, "tells_progress", None)
    return bool(tells) and not tells(ref)


def _done(tracker: Tracker, link: dict, reason: str) -> bool:
    """Whether the tracker was already told: of this kind of hold, whatever its reason says now, or of this reason."""
    replied = link.get("replied")
    if replied == reason + POSTED:
        return True
    if (hold := failures.hold_of(link)) and link.get("replied_hold") == hold:
        return True
    return replied == reason and not _skips_progress(tracker, link["ref"])


def reply_for(reason: str) -> str:
    """The comment that gives the reason, and what its reader can do."""
    return (
        f"Muxxy has not started work on this issue: {reason.rstrip('.')}.\n\n"
        "It reads the issue again every minute and picks up any change. An operator "
        "can also act on it from its goal's page in Muxxy."
    )


def reason_of(link: dict) -> str | None:
    """Why the goal's issue has no task, when it is open, still the goal's and has a reason; else None."""
    if link.get("task_id") or link.get("dropped") or link.get("state") != "open":
        return None
    return link.get("held_reason") or link.get("refused_reason") or None


async def write(goal: dict, tracker: Tracker, errors: list[str]) -> list[str]:
    """Comment on each of the goal's issues that is not started for a reason its tracker has not been given.
    Returns the refs written to; a comment that fails is added to errors and is tried again next sweep."""
    written = []
    for link in await asyncio.to_thread(_links, goal["id"]):
        reason = reason_of(link)
        if not reason or _done(tracker, link, reason):
            continue
        try:
            signed = Provenance(COMMENT, goal=goal["id"])
            # A step only a person can take is a model's words (the plan's, or its run's check's): the writing
            # pass reads it. Any other reason is this code's, or is composed of parts already prepared: the reason
            # a plan gave for a split went through the writing pass when the plan was saved (planning.plain_plan).
            stepped = link.get("held_kind") == person_steps.HOLD
            text, source = (
                (person_steps.told(reason), outbound.GENERATED) if stepped else (reply_for(reason), outbound.FIXED)
            )
            body = await outbound.for_tracker(text, link["ref"], outbound.COMMENT, source, provenance=signed)
            sent = await post_decision(tracker, link["ref"], body)
        except TrackerError as err:
            errors.append(f"{link['ref']}: could not tell its tracker why it is not started: {err}")
            continue
        if not sent:
            # The router never skips a comment that is not progress, so this is a state the code should not reach.
            log.warning(
                "%s: the comment on why it is not started was skipped; the reason is not saved",
                link["ref"],
                extra={"problem": "defect"},
            )
            continue
        await asyncio.to_thread(_save, link["ref"], reason + POSTED, failures.hold_of(link))
        written.append(link["ref"])
    return written


def _links(goal_id: str) -> list[dict]:
    with db.session(autocommit=True) as conn:
        return store.links(conn, goal_id)


def _save(ref: str, reason: str, hold: str) -> None:
    with db.session(autocommit=True) as conn:
        store.set_link_replied(conn, ref, reason, hold)
