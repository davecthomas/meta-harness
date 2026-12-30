"""Closing the issues a canceled goal's plan created.

A goal planned from a specification creates its tasks as issues in its tracker when its plan is approved.
Canceling the goal ended its tasks and left those issues open, with the goal's label, for nobody. With
`close_issues`, a cancel also closes them, as work that will not be done: "Won't Do" in Jira, closed as not
planned on GitHub. Each gets a comment that says why first (closing.py), and a close the tracker refused is
tried again without it.

Only issues the goal itself created are closed: those its plans created, by the record each plan keeps of
them; the parts it split one of its issues into; and any other that says so itself, in the provenance line
the planner signs each issue with. That last covers an issue an approval created and failed to record. An issue that existed before the goal is never closed,
nor one whose task has a pull request open: a parked task's, which the cancel leaves for the operator, and a
running task's, which the cancel stops with its pull request still open. Such an issue stays open until the
end of its pull request is recorded (sweep.py). One the tracker will not close stays open and is named in the
answer, with the tracker's reason.

A goal that has already ended can have them closed too:

    GET  /v1/goals/{id}/left-open        the open issues the goal created, for its page to list
    POST /v1/goals/{id}/close-left-open  close them as not planned; 409 while the goal is still open

A goal canceled before a cancel could close anything, or met with duplicates left over, would otherwise keep
its issues open in the tracker with no way from the console to close them.

An ended goal's next-steps read lists every issue it left open, created or not, from the same function as
left-open (`left_issues`), and each says whether Close as not planned closes it (whats_left.py).
"""

from meta_harness import spoken
from meta_harness import errors
import asyncio
from functools import partial
from typing import Any, Callable

from fastapi import Depends, FastAPI

from meta_harness import access_levels, db, outbound
from meta_harness.events.client import Events
from meta_harness.planner import board, closing, goal_moves, link_changes, plans, store
from meta_harness.run_service.provenance import COMMENT, ISSUE, Provenance
from meta_harness.run_service.provenance import parse as parse_provenance
from meta_harness.trackers.base import Issue, Tracker, TrackerError, read_each


def reason(who: str, status: str = "canceled", duplicate_of: str | None = None, moved_off: str | None = None) -> str:
    """Why the issue is closed, in its closing comment: a goal moved off a repo says so and never calls the goal
    canceled; a duplicate says which issue did its work; otherwise what became of the goal, which a met goal's
    issue must not be told was canceled."""
    if moved_off:
        return f"Closed as not planned: {who} moved the goal this issue was created for off {moved_off}."
    if duplicate_of:
        return (
            f"Closed as a duplicate of {duplicate_of}: it is the same work from the same goal, and the goal kept "
            "that one."
        )
    if status == "met":
        return (
            "Closed as not planned: the goal this issue was created for was met without it, and "
            f"{who} closed what it left open."
        )
    return f"Closed as not planned: {who} canceled the goal this issue was created for."


# A goal whose work is over: its issues are no longer waiting for a task of its own.
ENDED = goal_moves.ENDED


def _ended_pull_requests(held: dict[str, str]) -> set[str]:
    """Which of these tasks, each given with the pull request it holds now, have that pull request's end recorded."""
    with db.session(autocommit=True) as conn:
        return store.ended_pull_requests(conn, held)


async def with_open_pull_request(goal_id: str, tasks: Any) -> list[str]:
    """The ids of the goal's tasks whose pull request may still be open, whose issues stay open: a cancel
    leaves a parked task's pull request for the operator and stops a running task with its pull request still
    open. One counts until the end of the pull request it holds now is recorded: merged with its task closed, closed
    by a person, or read by the sweep's watch of ended tasks. Raises TaskApiError when the tasks cannot be read."""
    from meta_harness.planner.sweep import PULL_REQUEST_CLOSED_REASON

    every = await asyncio.to_thread(tasks.list, None, goal_id, None)
    with_pull = {
        task["id"]: task["pr_url"]
        for task in every
        if task.get("pr_url") and task["status"] != "closed" and task.get("status_reason") != PULL_REQUEST_CLOSED_REASON
    }
    if not with_pull:
        return []
    ended = await asyncio.to_thread(_ended_pull_requests, with_pull)
    return [task_id for task_id in with_pull if task_id not in ended]


def pull_open(link: dict, left: list[str] | None) -> bool | None:
    """Whether the issue's task holds a pull request that may still be open, so its issue stays open and is not
    another goal's to take. left: the tasks with_open_pull_request found, or None when the tasks could not be read,
    which leaves an issue with a task unknown (None)."""
    if not link.get("task_id"):
        return False
    return None if left is None else link["task_id"] in left


def _open_links(goal_id: str) -> tuple[list[dict], set[str]]:
    """The goal's open issues, and the refs it is on record as having created: by one of its plans, or as a
    part of an issue it split."""
    with db.session(autocommit=True) as conn:
        links = store.links(conn, goal_id)
        created = plans.created_refs(conn, goal_id)
        for link in links:
            created.update(link.get("split_into") or [])
        return [link for link in links if link["state"] == "open" and not link.get("dropped")], created


def _links(goal_id: str) -> list[dict]:
    with db.session(autocommit=True) as conn:
        return store.links(conn, goal_id)


def duplicate_of(link: dict, links: list[dict]) -> str | None:
    """The other issue of the goal that is the same work as this one (copies.py), preferring one whose work is
    done (closed): this issue is then its duplicate. None when no other issue shares its work's hash."""
    content = link.get("content_hash")
    if not content:
        return None
    same = [other for other in links if other["ref"] != link["ref"] and other.get("content_hash") == content]
    same.sort(key=lambda other: other["state"] == "open")
    return same[0]["ref"] if same else None


# The choice that fits an issue an ended goal left open, where one does.
CLOSE = "close"


def left_why(link: dict, links: list[dict]) -> tuple[dict[str, Any], str | None]:
    """Why the goal ended without finishing an issue it created, as a served sentence (said.fixed), and the choice
    that fits it: CLOSE for work that will not be done (a copy of work the goal kept, an issue Muxxy set aside
    before any task took it), None where another goal could still take it."""
    from meta_harness import said

    if same := duplicate_of(link, links):
        return said.fixed(f"It is the same work as {same}, which the goal kept."), CLOSE
    if aside := link.get("set_aside"):
        if aside == said.TASK_CANCELED:
            return said.fixed("Its task was canceled, and the goal went on without it."), None
        if link.get("task_id"):
            return said.fixed("Muxxy set its task aside, and the goal went on without it.", aside), None
        return said.fixed("Muxxy set it aside before any task took it, and the goal went on without it.", aside), CLOSE
    if held := link.get("held_reason") or link.get("refused_reason"):
        return said.fixed("It was waiting on something, so no task started on it.", held), None
    if link.get("task_id"):
        return said.fixed("Its task did not finish before the goal ended."), None
    return said.fixed("The goal ended before a task started on it."), None


def signed_by(body: str, goal_id: str) -> bool:
    """Whether an issue's text says the goal's plan created it: the provenance line the planner signs with."""
    return any(p.get("kind") == ISSUE and p.get("goal") == goal_id for p in parse_provenance(body or ""))


async def open_created(goal: dict, tracker: Tracker) -> list[dict]:
    """The goal's open issues that it created. One that is not on record is read from the tracker, and counts
    when its own text says this goal's plan made it. An issue that cannot be read is left out: nothing is
    closed on a guess."""
    links, created = await asyncio.to_thread(_open_links, goal["id"])
    read = await read_each(tracker.read, [link["ref"] for link in links if link["ref"] not in created])
    return [
        link
        for link in links
        if link["ref"] in created
        or (isinstance(issue := read.get(link["ref"]), Issue) and signed_by(issue.body, goal["id"]))
    ]


async def left_issues(goal: dict, tracker: Tracker, left: list[str] | None) -> list[dict]:
    """Each issue the goal holds open, oldest first: open, held, set aside, failed or refused when it ended. Each
    has its title, why the goal did not finish it and the choice that fits (left_why), whether its task's pull
    request may still be open (`pull_open`), and whether Close as not planned closes it (`closes`): the goal
    created it (open_created) and no pull request of it may be open. The one list behind left-open and the
    left issues of the next-steps read. Each says whether it is the goal's work in its own right (`card`,
    board.counts): a split issue whose parts run in its place is not, so the next-steps read lists its parts in its
    place. left-open still lists it, since Close as not planned closes it with the rest. left: as pull_open takes
    it."""
    links = await asyncio.to_thread(_links, goal["id"])
    created = {link["ref"] for link in await open_created(goal, tracker)}
    found = []
    for link in links:
        if link["state"] != "open":
            continue
        why, suggested = left_why(link, links)
        open_pull = pull_open(link, left)
        found.append(
            {
                "ref": link["ref"],
                "title": link.get("title") or link["ref"],
                "why": why,
                "suggested": suggested,
                "pull_open": open_pull,
                "closes": link["ref"] in created and open_pull is False,
                "card": board.counts(link),
            }
        )
    return found


def _closed(ref: str, events: Events, who: str) -> None:
    changed: list[link_changes.Change] = []
    with db.session(autocommit=True) as conn:
        store.set_link_state(conn, ref, "closed", changed)
    link_changes.record(events, changed, who)


async def close_created(
    goal: dict,
    tracker: Tracker,
    who: str,
    left: list[str],
    events: Events,
    only: set[str] | None = None,
    moved_off: dict[str, str] | None = None,
) -> dict[str, list[str]]:
    """Close each open issue the goal's plans created. left: the ids of the goal's tasks with a pull request
    open (with_open_pull_request), whose issues stay open. only: when given, just the created issues among
    these refs close. moved_off: ref to the repo the goal moved off, which words the comment for that issue
    as a move, not a cancel. Returns the refs closed, and for each one that could not be
    closed, the ref with why."""
    done: dict[str, list[str]] = {"closed": [], "errors": []}
    close = getattr(tracker, "close_unplanned", None)
    every = await asyncio.to_thread(_links, goal["id"])
    for link in await open_created(goal, tracker):
        ref = link["ref"]
        if pull_open(link, left) or (only is not None and ref not in only):
            continue
        if close is None:
            done["errors"].append(f"{ref}: its tracker has no way to close an issue as not planned. Close it there")
            continue
        said = reason(who, goal.get("status", "canceled"), duplicate_of(link, every), (moved_off or {}).get(ref))
        signed = Provenance(COMMENT, goal=goal["id"])
        body = partial(outbound.for_tracker, said, ref, outbound.COMMENT, outbound.FIXED, provenance=signed)
        try:
            if not await closing.close_with_reason(tracker, link, said, body, partial(close, ref)):
                done["errors"].append(f"{ref}: its tracker skipped the comment that says why, so the issue stays open")
                continue
        except (TrackerError, ValueError) as err:
            done["errors"].append(f"{ref}: {err}")
            continue
        await asyncio.to_thread(_closed, ref, events, who)
        done["closed"].append(ref)
    return done


# What left-open lists of each issue Close as not planned would close.
LISTED = ("ref", "title", "why", "suggested")


LEFT_OPEN_SPOKEN = spoken.Spoken(
    "Lists the open issues the ended goal created, with why each was left.",
    ("what issues did the goal leave open", "list the issues left open", "show the open issues the goal made"),
    takes={"goal_id": spoken.Input.goal()},
)

CLOSE_LEFT_OPEN_SPOKEN = spoken.Spoken(
    "Closes each open issue the ended goal created, as not planned.",
    (
        "close the goal's open issues",
        "close the issues the goal left open",
        "close the left open issues as not planned",
    ),
    takes={"goal_id": spoken.Input.goal()},
)


def register(
    app: FastAPI, operator: Callable[..., str], load: store.Load, tracker: Any, tasks: Any, events: Events
) -> None:
    """Adds the routes that list and close what an ended goal left open."""
    from meta_harness.planner.sweep import goal_tracker
    from meta_harness.tasks.client import TaskApiError

    @app.get("/v1/goals/{goal_id}/left-open", openapi_extra=spoken.route(LEFT_OPEN_SPOKEN))
    async def left_open(goal_id: str, who: str = Depends(operator)) -> dict:
        """The open issues the goal created, each with its title, why the goal did not finish it and the
        choice that fits (left_why): what a cancel with `close_issues`, or close-left-open, would close. So an
        issue whose task's pull request is still open is not listed. 404 for an unknown goal."""
        goal = await asyncio.to_thread(load, goal_id)
        try:
            kept = await with_open_pull_request(goal_id, tasks)
        except TaskApiError as err:
            raise errors.OutsideError(
                f"the goal's tasks could not be read ({err}).", "Reload the page to try again"
            ) from err
        found = await left_issues(goal, goal_tracker(tracker, goal), kept)
        return {"issues": [{key: item[key] for key in LISTED} for item in found if item["closes"]]}

    @app.post("/v1/goals/{goal_id}/close-left-open", openapi_extra=spoken.route(CLOSE_LEFT_OPEN_SPOKEN))
    async def close_left_open(goal_id: str, who: str = Depends(operator)) -> dict:
        """Close, as not planned, each open issue the ended goal created. Answers the refs `closed` and the
        `errors`, as a cancel with `close_issues` does, and keeps open the issue of each task whose pull
        request is still open (with_open_pull_request). 409 for a goal that is still open: cancel it first,
        since its issues are its work until then."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        if goal["status"] not in ENDED:
            raise errors.NotNow(
                f"the goal is {goal['status']}, so its open issues are still its work. Cancel the goal "
                "to close them, with the choice to close its issues turned on"
            )
        try:
            left = await with_open_pull_request(goal_id, tasks)
        except TaskApiError as err:
            raise errors.OutsideError(
                f"the goal's tasks could not be read ({err}), so nothing was closed.", "Try again"
            ) from err
        return await close_created(goal, goal_tracker(tracker, goal), who, left, events)
