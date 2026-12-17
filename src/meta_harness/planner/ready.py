"""Issues that are not in the status their project asks for before a goal takes them in.

A tracker says which status an issue waits for (`Issue.awaits_status`; for Jira, its project's pick-up status).
A goal leaves such an issue where it is: no task is made for it, and no plan is made over it. It is kept on the
goal's list as one that waits, for the goal's owner to include or leave out. Their answer is for the status
alone. Every other reason to hold an issue, such as an outsider having written it, still holds it.

Some issues wait for no status: one picked by hand or run anyway, one the goal's plan covers, a part of an
issue the goal split, and one that has a task. Muxxy moves an issue through its statuses as it works, so the status says
nothing about work that has begun.
"""

from typing import Any

from meta_harness import db, goal_repos, issue_text
from meta_harness.planner import sizing, store, yolo
from meta_harness.planner.tracker import acceptance_checks, issue_paths
from meta_harness.trackers.base import Issue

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
    """The status the goal's project asks for, "" when any open issue will do. The issue builder moves each
    issue Muxxy creates there to it, so each has to be complete before it is created."""
    read = getattr(tracker, "ready_status", None)
    return str(await read() or "") if read else ""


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
