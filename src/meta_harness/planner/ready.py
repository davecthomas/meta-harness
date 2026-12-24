"""Issues that are not in the status their project asks for before a goal takes them in.

A tracker says which status an issue waits for (`Issue.awaits_status`; for Jira, its project's pick-up status).
Muxxy picks up only issues in their pick-up status, by one test for every goal (`waits`): a goal leaves an issue
that waits where it is, makes no task for it and plans nothing over it. How the issue joined the goal changes
nothing. An issue a person chose (Include, a pick by hand, Run as written) is moved to its pick-up status first
(`move_in`), and taken in from there. Only work that has begun settles an issue whatever its status: one with a
task, and one the goal's approved plan took in, since Muxxy moves an issue through its statuses as it works. A part
of an issue the goal split was written in its pick-up status by the issue builder. An issue whose move there failed
is on the retry list (filings.py). A goal's sweep leaves it waiting, with no task, whatever the plan or the split
recorded of it. A new plan still reads it, so it plans no copy of it.

A project with statuses whose pick-up status nobody chose has nothing ready: each of its issues waits for
`NOT_CHOSEN`, Needs you asks a sysadmin to choose one, and the goal says why. `chosen` is the one check that refuses
such a project before Muxxy files an issue there or starts a goal on it. A tracker with no statuses (GitHub, Muxxy's
own) has an open issue ready.

An issue that waits for a chosen status is kept on the goal's list, for its owner to include, which moves it, or to
leave out. Their answer is for the status alone. Every other reason to hold an issue, such as an outsider having
written it, still holds it.
"""

import logging
from typing import Any

from meta_harness import db, goal_repos, issue_text
from meta_harness.events.client import Events
from meta_harness.planner import filings, link_changes, sizing, store, yolo
from meta_harness.planner.tracker import acceptance_checks, issue_paths
from meta_harness.trackers.base import (
    NO_STATUS,
    NOT_CHOSEN,
    UNSET,
    Issue,
    NoPickupStatus,
    Pickup,
    TrackerError,
    TrackerSettingError,
)

log = logging.getLogger("meta_harness.planner")

LEAVE_OUT = "leave_out"
# What settles an issue whatever its status: work that has begun.
SETTLED = ("task_id", "planned_at")


def waits(issue: Issue, link: dict[str, Any] | None, part: bool = False, unmoved: bool = False) -> bool:
    """Whether the goal leaves the issue where it is, for its status: the one test of every goal. link: the goal's
    link to it, None before it has one. part: it is a part of an issue this goal split. unmoved: it is on the retry
    list (filings.waiting_refs): Muxxy filed it and its move to the pick-up status failed. Then only its task settles
    it: the plan's record of it and its place in a split were written before the move, and say nothing of its status.
    Taken in from Draft, it would start a task, and the retry list would stop trying to move it."""
    link = link or {}
    if not issue.awaits_status or link.get("task_id"):
        return False
    if unmoved:
        return True
    return not (part or link.get("planned_at"))


def moved_away(issue: Issue, link: dict[str, Any], part: bool = False) -> bool:
    """Whether somebody moved the issue out of the way of its task, which Muxxy then starts no more by itself: a person's
    press still does. Muxxy moves an issue along as its task works and leaves it there when the task stops, so one in the
    status Muxxy last put it in (`moved_to`, own_edits.py) stays in work, as does one in its pick-up status. For a link
    from before Muxxy kept that, any status its tracker counts as work under way does, and so does one that the goal
    would take in from where it is (`waits`). A project whose pick-up status nobody chose says nothing about a move."""
    if not issue.awaits_status or unchosen(issue):
        return False
    if link.get("moved_to"):
        return issue.status != link["moved_to"]
    return not issue.in_progress and waits(issue, {**link, "task_id": None}, part)


def recorded_only(issue: Issue, link: dict[str, Any] | None, part: bool = False) -> bool:
    """Whether only a plan's record or a split would settle the issue: it is out of its pick-up status, with no task.
    Then the retry list decides whether it waits (`waits`), and is read for it alone (`unmoved`)."""
    link = link or {}
    return bool(issue.awaits_status) and not link.get("task_id") and (part or bool(link.get("planned_at")))


def unmoved(events: Any, ref: str) -> bool:
    """Whether the issue at REF is on the retry list (filings.waiting_refs), for `waits`. A list that cannot be read
    counts it as on it: an issue out of its pick-up status then waits for the next look, rather than start from
    Draft."""
    try:
        return ref in filings.waiting_refs(events)
    except Exception as err:  # noqa: BLE001 - the issue waits for the next look
        log.warning(
            "could not read which issues wait to be moved to their pick-up status: %s",
            err,
            extra={"problem": "outside"},
        )
        return True


def waiting(link: dict[str, Any]) -> bool:
    """Whether the link is of an issue that waits for a status, as the last sweep found it."""
    return bool(
        link.get("awaits_status")
        and link.get("state") == "open"
        and not any(link.get(key) for key in SETTLED)
        and not link.get("dropped")
    )


def unchosen(found: Any) -> bool:
    """Whether an issue, or a goal's link to one, waits because its project's pick-up status is not chosen."""
    awaits = found.get("awaits_status") if isinstance(found, dict) else getattr(found, "awaits_status", "")
    return awaits == NOT_CHOSEN


def record(goal: dict[str, Any], issues: list[Issue], events: Events) -> list[dict[str, Any]]:
    """Keep on the goal's list the issues planning leaves out for their status, so its owner can choose, and
    no longer ask about one that waits for nothing now. Returns the ones nobody has chosen for yet.

    issues: every issue of the goal that waits for a status now.

    A goal in planning is not swept, so its planning run is what finds them. An issue another goal holds is
    left to that goal."""
    refs = {issue.ref for issue in issues}
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        for link in store.links(conn, goal["id"]):
            if waiting(link) and link["ref"] not in refs:
                store.set_link_status(conn, link["ref"], goal["id"], None, None)
        for issue in issues:
            link = store.link(conn, issue.ref)
            if link and link["goal_id"] != goal["id"]:
                continue
            if not link:
                repo = goal_repos.item_repo(goal["repos"], issue.repo)
                title, labels = issue.title[:300], list(dict.fromkeys(issue.labels))
                waits = issue.depends_on
                store.save_link(conn, issue.ref, goal["id"], repo, "open", waits, None, None, title, labels, changed)
            store.set_link_status(conn, issue.ref, goal["id"], issue.status, issue.awaits_status)
        links = store.links(conn, goal["id"])
    link_changes.record(events, changed, "planner")
    return undecided(links)


def undecided(links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The issues that wait for a chosen status and that the goal's owner has not left out: what Choose issues asks
    about. One whose project has no pick-up status is a sysadmin's to settle (unchosen_of), so nobody is asked to
    include it."""
    return [link for link in links if waiting(link) and not unchosen(link) and link.get("status_choice") != LEAVE_OUT]


def unchosen_of(links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The issues that wait because their project's pick-up status is not chosen: the goal takes in none of them
    until a sysadmin chooses one."""
    return [link for link in links if waiting(link) and unchosen(link)]


def waits_for_choice(goal_id: str) -> bool:
    """Whether the goal has an issue nobody has chosen for yet, as it was last found."""
    with db.session(autocommit=True) as conn:
        return bool(undecided(store.links(conn, goal_id)))


def waits_for_pickup(goal_id: str) -> bool:
    """Whether the goal has an issue that waits for its project's pick-up status to be chosen, as it was last
    found."""
    with db.session(autocommit=True) as conn:
        return bool(unchosen_of(store.links(conn, goal_id)))


def set_aside(link: dict[str, Any], goal: dict[str, Any]) -> bool:
    """Whether the goal goes on without the issue, so it can be met while the issue stays open: its owner left
    it out, or the goal is yolo, which asks nobody. Never one whose project has no pick-up status: the goal waits
    for a sysadmin to choose one, and Needs you says so."""
    if not waiting(link) or unchosen(link):
        return False
    return link.get("status_choice") == LEAVE_OUT or goal.get("autonomy") == yolo.YOLO


async def pickup(tracker: Any) -> Pickup:
    """The pick-up state of the project TRACKER is bound to (Tracker.ready_status): no statuses, not chosen, or a
    status by name. Wherever Muxxy finds a project whose pick-up status is not chosen, what needs the operator lists
    it for a sysadmin, once, until one is chosen (filings.pickup_read). A tracker with no such read has no
    statuses."""
    read = getattr(tracker, "ready_status", None)
    found = await read() if read is not None else Pickup(NO_STATUS)
    if said := filings.pickup_read(found):
        log.warning(
            "Muxxy found a project with no pick-up status. %s",
            said,
            extra={"problem": "setup", "fix_at": "config:trackers"},
        )
    return found


async def chosen(tracker: Any) -> Pickup:
    """The one check before Muxxy files an issue in a project or starts a goal on it: the project's pick-up state,
    refused while nobody chose its pick-up status, since nothing there would ever be ready. A tracker with no
    statuses (GitHub, Muxxy's own) passes: an issue there is written open, which is ready.

    Raises:
        NoPickupStatus: The project has statuses and no pick-up status. Its text says where a sysadmin chooses one.
    """
    found = await pickup(tracker)
    if found.state == UNSET:
        raise NoPickupStatus(found.said)
    return found


async def move_in(tracker: Any, ref: str) -> Pickup:
    """Moves an issue a person chose (Include, a pick by hand, Run as written) to its project's pick-up status, so
    Muxxy takes it in from there as it takes any issue. One already there, or of a tracker with no statuses, stays
    as it is. Returns its project's pick-up state.

    Raises:
        NoPickupStatus: Its project has no pick-up status to move it to.
        TrackerError: It did not move, saying why; it still waits. A setting error when the tracker's workflow
            refused the move.
    """
    found = await chosen(tracker)
    if found.state == NO_STATUS:
        return found
    tried = await filings.move_chosen(tracker, ref)
    if tried.state in ("", filings.READY):
        return found
    status = found.status or "its pick-up status"
    said = f"The tracker didn't move it to {status}, so Muxxy can't pick it up: {tried.reason}"
    if tried.state == filings.NO_PICKUP:
        raise NoPickupStatus(tried.reason)
    if isinstance(tried.error, TrackerSettingError):
        raise TrackerSettingError(said, fix_at=tried.error.fix_at)
    raise TrackerError(said, retryable=isinstance(tried.error, TrackerError) and tried.error.retryable)


async def move_picked(tracker: Any, refs: list[str]) -> list[str]:
    """Moves each issue a person picked by hand to its project's pick-up status (move_in). Returns a sentence for
    each one that did not move, which waits on the goal until it is in that status or its owner includes it."""
    said = []
    for ref in refs:
        try:
            await move_in(tracker, ref)
        except (TrackerError, ValueError) as err:
            said.append(f"{ref}: {str(err).rstrip('.')}.")
    return said


def incomplete(drafts: list[dict[str, Any]]) -> list[str]:
    """Each of a plan's new tasks that has no acceptance checks or no paths, said with what to do. A draft's
    outcome is the sizing's to judge, when its planning run ends (draft_sizes.py)."""
    said = []
    for draft in drafts:
        body = str(draft.get("body") or "")
        if lacks := issue_text.lacking(acceptance_checks(body), issue_paths(body)):
            named = " and ".join(sizing.MISSING_WORDS[part] for part in lacks)
            said.append(f"the task {draft['draft_id']} lacks {named}. Edit it to add what it lacks")
    return said


def needs(found: list[dict[str, str]] | None, already: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the goal's page asks for its issues the issue builder could not move to their pick-up status
    (filings.unmoved_of): one need, on the first of them that no other need is about."""
    asked = {need.get("ref") for need in already}
    left = [item for item in found or [] if item["ref"] not in asked]
    if not left:
        return []
    first = left[0]
    others = f" The same is true of {len(left) - 1} more." if len(left) > 1 else ""
    reason = first["reason"].rstrip(".")
    what = f"{first['ref']} was created but not moved to the status its project needs: {reason}.{others}"
    return [{"what": what, "ref": first["ref"], "action": "open_issue", "task_id": "", "pr_url": ""}]
