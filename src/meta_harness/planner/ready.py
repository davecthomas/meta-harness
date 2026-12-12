"""Issues that are not in the status their project asks for before a goal takes them in.

A tracker says which status an issue waits for (`Issue.awaits_status`; for Jira, its project's pick-up status).
A goal leaves such an issue where it is: no task is made for it, and no plan is made over it. It is kept on the
goal's list as one that waits, for the goal's owner to include or leave out. Their answer is for the status
alone. Every other reason to hold an issue, such as an outsider having written it, still holds it.

Some issues wait for no status: one picked by hand or run anyway, one the goal's plan covers, a part of an
issue the goal split, and one that has a task. Muxxy moves an issue through its statuses as it works, so the status says
nothing about work that has begun.
"""

import logging
from typing import Any

from meta_harness import db, goal_repos
from meta_harness.events.client import stable_event_id
from meta_harness.planner import store, yolo
from meta_harness.planner.tracker import acceptance_checks, issue_paths
from meta_harness.trackers.base import MOVED, Issue

log = logging.getLogger("meta_harness.planner")

# An issue Muxxy created that could not be moved to the status its project asks for.
EVENT = "issue_not_ready"
# The most of those events a goal's page reads, newest first.
EVENTS_READ, LAST = 500, 2**62
INCLUDE, LEAVE_OUT = "include", "leave_out"
# What settles an issue whatever its status: work that has begun, or someone having chosen it already.
SETTLED = ("task_id", "picked", "run_anyway", "planned_at")


def waits(issue: Issue, link: dict[str, Any] | None, part: bool = False) -> bool:
    """Whether the goal leaves the issue where it is, for its status. link: the goal's link to it, None before
    it has one. part: it is a part of an issue this goal split."""
    link = link or {}
    if not issue.awaits_status or part:
        return False
    return not any(link.get(key) for key in SETTLED) and link.get("status_choice") != INCLUDE


def waiting(link: dict[str, Any]) -> bool:
    """Whether the link is of an issue that waits for a status, as the last sweep found it."""
    return bool(
        link.get("awaits_status")
        and link.get("state") == "open"
        and not any(link.get(key) for key in SETTLED)
        and not link.get("dropped")
        and link.get("status_choice") != INCLUDE
    )


def record(goal: dict[str, Any], issues: list[Issue]) -> list[dict[str, Any]]:
    """Keep on the goal's list the issues planning leaves out for their status, so its owner can choose, and
    no longer ask about one that waits for nothing now. Returns the ones nobody has chosen for yet.

    issues: every issue of the goal that waits for a status now.

    A goal in planning is not swept, so its planning run is what finds them. An issue another goal holds is
    left to that goal."""
    refs = {issue.ref for issue in issues}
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
                store.save_link(conn, issue.ref, goal["id"], repo, "open", issue.depends_on, None, None, title, labels)
            store.set_link_status(conn, issue.ref, goal["id"], issue.status, issue.awaits_status)
        return undecided(store.links(conn, goal["id"]))


def undecided(links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The issues that wait for a status and that the goal's owner has chosen nothing for."""
    return [link for link in links if waiting(link) and not link.get("status_choice")]


def waits_for_choice(goal_id: str) -> bool:
    """Whether the goal has an issue nobody has chosen for yet, as it was last found."""
    with db.session(autocommit=True) as conn:
        return bool(undecided(store.links(conn, goal_id)))


def set_aside(link: dict[str, Any], goal: dict[str, Any]) -> bool:
    """Whether the goal goes on without the issue, so it can be met while the issue stays open: its owner left
    it out, or the goal is yolo, which asks nobody."""
    return waiting(link) and (link.get("status_choice") == LEAVE_OUT or goal.get("autonomy") == yolo.YOLO)


async def asked_for(tracker: Any) -> str:
    """The status the goal's project asks for, "" when any open issue will do. Muxxy moves each issue it
    creates there to it, so each has to be complete before it is created."""
    read = getattr(tracker, "ready_status", None)
    return str(await read() or "") if read else ""


def incomplete(drafts: list[dict[str, Any]]) -> list[str]:
    """Each of a plan's new tasks that has no acceptance checks or no paths, said with what to do. A draft's
    outcome is the sizing's to judge, when its planning run ends (draft_sizes.py)."""
    said = []
    for draft in drafts:
        body = str(draft.get("body") or "")
        parts = (("acceptance checks", acceptance_checks(body)), ("a Paths: line", issue_paths(body)))
        if lacks := [name for name, has in parts if not has]:
            said.append(f"the task {draft['draft_id']} lacks {' and '.join(lacks)}. Edit it to add what it lacks")
    return said


async def make_ready(goal: dict[str, Any], tracker: Any, ref: str, events: Any) -> bool:
    """Moves an issue Muxxy created to the status its project asks for. Returns whether it moved. Never raises:
    one the tracker will not move is reported, and it stays the goal's, with its work going on.

    A project that names no pick-up status is no problem here, unlike for an issue filed on its own
    (filings.settle): the goal created the issue, and a goal whose project asks for no status takes in any open
    issue."""
    move = getattr(tracker, "make_ready", None)
    if move is None:
        return False
    try:
        return (await move(ref)).outcome == MOVED
    except Exception as err:  # noqa: BLE001 - reported; the issue is made, and the goal works on it
        # Most often the issue's workflow has no move to the project's pick-up status, a tracker setting.
        log.warning(
            "goal %s: %s could not be moved to its project's status: %s",
            goal["id"],
            ref,
            err,
            extra={"problem": "setup", "fix_at": "config:trackers"},
        )
        events.emit(
            EVENT,
            {"goal_id": goal["id"], "ref": ref, "reason": str(err)},
            actor="planner",
            tags={"goal_id": goal["id"]},
            event_id=stable_event_id(EVENT, goal["id"], ref),
        )
        return False


def not_moved(events: Any, goal_id: str, links: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The goal's open issues that could not be moved, newest first, each with why. Empty when the events
    cannot be read: the page shows the rest."""
    open_refs = {link["ref"] for link in links if link.get("state") != "closed"}
    try:
        found = events.read(0, EVENTS_READ, before_position=LAST, event_type=EVENT)["events"]
    except Exception as err:  # noqa: BLE001 - the page goes on without them
        log.warning("goal %s: could not read its %s events: %s", goal_id, EVENT, err, extra={"problem": "outside"})
        return []
    out: dict[str, dict[str, str]] = {}
    for event in sorted(found, key=lambda e: int(e.get("position") or 0), reverse=True):
        payload = event.get("payload") or {}
        if payload.get("goal_id") == goal_id and payload.get("ref") in open_refs:
            out.setdefault(payload["ref"], {"ref": payload["ref"], "reason": str(payload.get("reason") or "")})
    return list(out.values())


def needs(found: list[dict[str, str]] | None, already: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the goal's page asks for the issues that could not be moved: one need, on the first of them that
    no other need is about."""
    asked = {need.get("ref") for need in already}
    left = [item for item in found or [] if item["ref"] not in asked]
    if not left:
        return []
    first = left[0]
    others = f" The same is true of {len(left) - 1} more." if len(left) > 1 else ""
    reason = first["reason"].rstrip(".")
    what = f"{first['ref']} was created but not moved to the status its project needs: {reason}.{others}"
    return [{"what": what, "ref": first["ref"], "action": "open_issue", "task_id": "", "pr_url": ""}]
