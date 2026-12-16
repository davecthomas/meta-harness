"""What a goal leaves for later, gathered from Muxxy's own records with no model call (docs/specs/goal-whats-left.md).

A goal's next-steps read (next_steps.py) answers with two groups beside the planner's suggestions:

- Its follow-ups: each issue a merged pull request's review findings went on (follow_ups.py), filed for them or
  added to as a comment, from the goal's `follow_ups_filed` and `follow_ups_added` events. On any goal, running or
  ended, since no goal holds them. The event holds the issue's ref, the pull request and its number of findings.
  Its title, status and acceptance checks come from a tracker read: every issue is read together, and each read is
  kept for ISSUE_SECONDS, since a page reads again every few seconds while the planner writes suggestions. An issue
  the tracker does not answer for keeps what its events hold and says so (UNREAD).
- The issues it left: on an ended goal only, each issue it held open when it ended, with the reason Muxxy recorded
  (cancel_issues.left_issues, the list behind left-open too). A running goal still holds these, and a new goal
  could not take one in (store.add_refs).

Each item says whether a goal can be started from it, and why not (`startable`), and each left issue whether Close
as not planned closes it. Decided here once, so no page works either out. Nothing here fails the read: an event
service or a task service that does not answer leaves what it would have told out, and says so.
"""

import asyncio
from typing import Any

from meta_harness import db, errors, kept, work
from meta_harness.events import pages
from meta_harness.planner import cancel_issues, follow_ups, goal_moves, store
from meta_harness.planner.sweep import goal_tracker
from meta_harness.trackers.base import Issue, read_each

# The events that name each issue a goal's review findings went on after a merge.
RECORDED = f"{follow_ups.FILED},{follow_ups.ADDED}"
# How long one follow-up's tracker read is kept: a page reads every few seconds while suggestions are written.
ISSUE_SECONDS = 60.0
_issues = kept.Answers()

# Why an item has no start button, for the page to say in its place.
CLOSED = "It's closed in the tracker. Reopen it there to work on it again."
HELD = "An open goal has it already. Follow its work there."
PULL_OPEN = (
    "Its pull request is still open, so a new goal would take over this goal's task. Merge or close the pull "
    "request first."
)
TASKS_UNREAD = "Muxxy couldn't read this goal's tasks to check for an open pull request. Reload the page to try again."
# What an item or the read could not show, and what to do.
UNREAD = (
    "Muxxy couldn't read this issue in its tracker, so its title, status and checks are missing. Reload the page "
    "to try again."
)
FOLLOW_UPS_UNREAD = "Muxxy couldn't read this goal's follow-ups just now. Reload the page to try again."


def startable(closed: bool = False, held_by: dict | None = None, pull_open: bool | None = False) -> dict[str, Any]:
    """Whether a goal can be started from an item, and why not: its issue is closed; an open goal holds it; or its
    task's pull request may still be open (cancel_issues.pull_open, None when the tasks could not be read), so a new
    goal would take over the old goal's task."""
    if closed:
        why = CLOSED
    elif held_by:
        why = HELD
    elif pull_open:
        why = PULL_OPEN
    elif pull_open is None:
        why = TASKS_UNREAD
    else:
        why = ""
    return {"can_start": not why, "why_not": why}


def recorded(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry for each follow-up issue, in the order first recorded: its ref, each pull request whose findings
    went on it with how many (as first recorded), and the goal's issues those pull requests closed."""
    by_ref: dict[str, dict[str, Any]] = {}
    for event in sorted(found, key=lambda e: e["position"]):
        payload = event.get("payload") or {}
        ref = str(payload.get("ref") or "")
        if not ref:
            continue
        entry = by_ref.setdefault(ref, {"ref": ref, "pull_requests": [], "from_refs": []})
        url = str(payload.get("pr_url") or "")
        if url and url not in [pull["url"] for pull in entry["pull_requests"]]:
            entry["pull_requests"].append({"url": url, "findings": int(payload.get("findings") or 0)})
        if (from_ref := payload.get("from_ref")) and from_ref not in entry["from_refs"]:
            entry["from_refs"].append(from_ref)
    return list(by_ref.values())


async def _read(tracker: Any, refs: list[str]) -> dict[str, Issue | str]:
    """Each follow-up as its tracker has it, read together and kept for ISSUE_SECONDS for whoever may see it."""
    seen = work.current()
    who = kept.audience(seen.is_admin, seen.for_user or "")

    async def read(ref: str) -> Issue:
        async def build() -> tuple[Issue, bool]:
            return await tracker.read(ref), True

        return await _issues.answer_async(("follow-up", ref), who, build, seconds=ISSUE_SECONDS)

    return await read_each(read, refs)


def _known(goal_id: str, refs: list[str]) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """The repo of each of the goal's issues, and the open goal that holds each of these follow-ups."""
    with db.session(autocommit=True) as conn:
        repos = {link["ref"]: link["repo"] for link in store.links(conn, goal_id) if link.get("repo")}
        return repos, store.holding(conn, refs)


def _follow_up(
    entry: dict[str, Any], issue: Issue | str, repos: dict[str, str], holder: dict[str, str] | None
) -> dict[str, Any]:
    """One follow-up as the read serves it. Its repos are those Muxxy filed it in, the repos of the goal's issues
    its pull requests closed; the tracker's, when those are not on record."""
    if isinstance(issue, Issue):
        closed: bool | None = issue.state == "closed"
        shown = {"title": issue.title, "status": issue.status, "closed": closed, "checks": list(issue.checks)}
        own, unread = [issue.repo] if issue.repo else [], ""
    else:
        closed, shown, own, unread = None, {"title": "", "status": "", "closed": None, "checks": []}, [], UNREAD
    filed_in = list(dict.fromkeys(repos[ref] for ref in entry["from_refs"] if ref in repos))
    return {
        "ref": entry["ref"],
        **shown,
        "pull_requests": entry["pull_requests"],
        "repos": filed_in or own,
        "held_by": holder,
        **startable(closed=bool(closed), held_by=holder),
        "unread": unread,
    }


async def follow_ups_of(goal: dict, tracker: Any, events: Any) -> tuple[list[dict[str, Any]], str]:
    """The goal's follow-ups, oldest first, and why the list may be missing some ("" when it is whole)."""
    try:
        found = await asyncio.to_thread(pages.every, events.read, goal_id=goal["id"], event_type=RECORDED)
    except errors.OutsideError:
        # The event client has logged the failure already, after its own tries.
        return [], FOLLOW_UPS_UNREAD
    entries = recorded(found)
    if not entries:
        return [], ""
    refs = [entry["ref"] for entry in entries]
    issues, (repos, holders) = await asyncio.gather(_read(tracker, refs), asyncio.to_thread(_known, goal["id"], refs))
    return [_follow_up(entry, issues[entry["ref"]], repos, holders.get(entry["ref"])) for entry in entries], ""


async def left_of(goal: dict, tracker: Any, tasks: Any) -> list[dict[str, Any]]:
    """The issues the ended goal left open, each with whether a goal can be started from it (`startable`) and
    whether Close as not planned closes it (`can_close`). [] for a goal that has not ended: its issues are still
    its own."""
    if goal["status"] not in goal_moves.ENDED:
        return []
    try:
        left: list[str] | None = await cancel_issues.with_open_pull_request(goal["id"], tasks)
    except errors.OutsideError:
        # The task client has logged the failure already. Each issue with a task then says it could not tell.
        left = None
    found = await cancel_issues.left_issues(goal, goal_tracker(tracker, goal), left)
    return [
        {
            **{key: item[key] for key in cancel_issues.LISTED},
            **startable(pull_open=item["pull_open"]),
            "can_close": item["closes"],
        }
        for item in found
    ]


async def of_goal(goal: dict, tracker: Any, tasks: Any, events: Any) -> dict[str, Any]:
    """The goal's follow-ups and, on an ended goal, the issues it left, as the next-steps read adds them. `unread`
    says why the follow-ups may be missing some, and what to do."""
    (follow, unread), left = await asyncio.gather(follow_ups_of(goal, tracker, events), left_of(goal, tracker, tasks))
    return {"follow_ups": follow, "left": left, "unread": unread}
