"""A task takes its issue as it is now before each start, so an edit of the issue reaches the run.

    POST /v1/refresh/{task_id}    give the task its issue's text, and say whether it may start (Muxxy's services alone)

Only a task the sweep's intake made from an issue is refreshed. A plan's task and the fix of a document have text of
their own. Four places ask for it: the goal's sweep, for each stopped or blocked task, with the issues it has read
already; the Task API, before a press or the Task Manager starts a task (tasks/refreshing.py); and the scheduler, for a
queued task that is about to start again (scheduler/admission.py).

The text is written as the intake writes it (issue_task.py), with what the plan and a person decided of what it waits
for (store.waits_of). Its size, spend limit and tier stay. An outsider's edit is held to be read, and until then the
task keeps the text that was read. An edit starts nothing here, whoever made it.

What the issue then says about a start: it must be open, the goal's access must reach the workflow files it names, nobody
may have moved it out of the way (ready.moved_away), and the issues it waits for must be closed. A person's press answers
for a move made before it, and for no later one. A task that goes on at its open
pull request is asked for none of these, since its work is done and only that pull request is left."""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, NamedTuple

from fastapi import Depends, FastAPI
from pydantic import BaseModel

from meta_harness import db, errors, inbound, owners, spoken, work
from meta_harness.events.client import Events
from meta_harness.planner import filings, goal_moves, issue_task, muxxy_devs, own_edits, ready, store, sweep
from meta_harness.planner.tracker import Issue, Tracker
from meta_harness.stop_steps.checked import Seen
from meta_harness.tasks import kinds
from meta_harness.tasks.client import TaskApiError, TaskClient
from meta_harness.trackers.base import TrackerError

# What a look at a task's issue says of its next start. MOVED: somebody started or ended the task meanwhile.
GO, BLOCKED, HELD, MOVED = "go", "blocked", "held", "moved"
# How long one look may take. Whoever asks for it waits longer (client.py LOOK_WAIT_SECONDS), so they hear why.
LOOK_SECONDS = 10.0


class Unread(errors.OutsideError):
    """The task's issue could not be read from its tracker, so what the task would run from is not known."""


@dataclass(frozen=True)
class Found:
    """What a look at a task's issue found. why: what holds the task, as the end of a sentence. waits: the open issues
    that block it. written: whether what the task says changed."""

    state: str = GO
    why: str = ""
    waits: list[str] = field(default_factory=list)
    written: bool = False


@dataclass(frozen=True)
class Taken:
    """The task's text after a look at its issue. waits: the issues it waits for. issue: None while an outsider's edit
    of it waits to be read, so nothing in it counts yet."""

    waits: list[str]
    issue: Issue | None
    written: bool = False


def from_issue(task: Mapping[str, Any], link: Mapping[str, Any] | None) -> bool:
    """Whether the sweep's intake made the task, from the issue of this link."""
    return link is not None and link["task_id"] == task["id"] and not link.get("dropped") and not kinds.of(task)


def waits_for(issue: Issue, link: dict[str, Any] | None) -> list[str]:
    """Every issue the task of this one waits for: those the issue names and those its plan does, without the ones a
    person waived (store.waits_of)."""
    return [ref for ref in store.waits_of(issue.depends_on, link) if ref != issue.ref]


async def take(
    goal: dict[str, Any],
    link: dict[str, Any],
    task: dict[str, Any],
    issue: Issue,
    tracker: Tracker,
    tasks: TaskClient,
    events: Events,
) -> Taken | None:
    """Writes to the task what its issue says now, each field that differs in any character, and what it waits for to
    the issue's link too. None when the task moved since it was read: nothing was written.

    Raises:
        TaskApiError: The Task API did not take it.
    """
    text = issue_task.text_of(issue, task["repo"], link)
    waits = waits_for(issue, link)
    has = await asyncio.to_thread(_words, task["id"])
    differs = text != {**{name: task.get(name) for name in text}, "paths": task.get("paths") or None, "words": has.task}
    same = not differs and waits == (task.get("depends_on") or []) and waits == (link["depends_on"] or [])
    if same and link.get("held_kind") != sweep.REREAD:
        return Taken(waits, issue)
    outsider = await muxxy_devs.outsider(issue, goal, source=tracker)
    if not await sweep.read_or_held(goal, issue, link, outsider, events):
        return Taken(link["depends_on"] or [], None)
    if same:
        return Taken(waits, issue)
    if differs or waits != (task.get("depends_on") or []):
        try:
            own = has.muxxy is not None and text["words"] == has.muxxy
            await asyncio.to_thread(tasks.take_text, task["id"], Seen.of(task), **text, depends_on=waits, own=own)
        except TaskApiError as err:
            if err.status != 409:
                raise
            return None
    await asyncio.to_thread(sweep.set_waits, issue.ref, goal["id"], waits)
    return Taken(waits, issue, written=True)


async def refresh(
    goal: dict[str, Any],
    link: dict[str, Any],
    task: dict[str, Any],
    issue: Issue,
    tracker: Tracker,
    tasks: TaskClient,
    events: Events,
    anew: bool,
    person: bool,
) -> Found:
    """Gives the task its issue's text and says whether it may start. anew: the start runs the issue's work, where one
    that goes on at an open pull request does not. person: a person asks for the start now, so an issue somebody moved
    holds nothing, and its task may start from where the issue is until somebody moves it again."""
    taken = await take(goal, link, task, issue, tracker, tasks, events)
    if taken is None:
        return Found(MOVED)
    if not anew:
        return Found(written=taken.written)
    if issue.state != "open":
        return Found(HELD, "its issue is closed. Reopen the issue to start it", written=taken.written)
    if taken.issue is not None:
        why, _ = await issue_task.no_access(task["repo"], issue.paths)
        if why:
            return Found(HELD, why, written=taken.written)
    moved_to = await asyncio.to_thread(_moved_to, issue.ref)
    if ready.moved_away(issue, moved_to):
        if person:
            await asyncio.to_thread(own_edits.starts_from, issue.ref, issue.status)
        elif not await asyncio.to_thread(_still_to_move, issue.ref, events):
            back = moved_to or issue.awaits_status
            why = f"somebody moved its issue to {issue.status}. Move the issue back to {back} to start it"
            return Found(HELD, why, written=taken.written)
    # A goal that has ended is swept no more, so nothing would free a task it blocked.
    if goal["status"] not in goal_moves.ENDED:
        waits = [ref for ref in taken.waits if await sweep.is_open(ref, tracker)]
        if waits:
            return Found(BLOCKED, waits=waits, written=taken.written)
    return Found(written=taken.written)


class RefreshIn(BaseModel):
    """What the start is that asks (refresh)."""

    anew: bool = True
    person: bool = False


def register(app: FastAPI, operator: Callable[..., str], events: Events, tracker: Tracker, tasks: TaskClient) -> None:
    """Adds the route. tracker: every connected tracker, which gives the goal's own."""

    @app.post(
        "/v1/refresh/{task_id}",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "Only Muxxy's own services call it, just before a task starts. A person presses Retry instead."
            )
        ),
    )
    async def refresh_task(task_id: str, body: RefreshIn, who: str = Depends(operator)) -> dict[str, Any]:
        """Gives the task its issue's text as it is now and says whether it may start: go, held with why, or blocked by
        an issue it waits for. A queued task that has to wait for one is made blocked here. It takes no lock of the goal:
        the planner's own routes ask the Task API for a start while they hold one."""
        if owners.asking() is not None:
            raise inbound.NotAllowed("Only Muxxy's own services ask for this. Press Retry on the task's page instead")
        task = await asyncio.to_thread(tasks.get, task_id)
        link, goal = await asyncio.to_thread(_whose, task)
        if link is None or goal is None or not from_issue(task, link):
            return asdict(Found())
        try:
            async with asyncio.timeout(LOOK_SECONDS):
                with work.Work.for_goal(goal).run():
                    mine = sweep.goal_tracker(tracker, goal)
                    found = await _look(goal, link, task, mine, tasks, events, body)
        except TimeoutError as err:
            raise Unread("Muxxy could not check the task's issue in time.") from err
        return asdict(found)


async def _look(
    goal: dict[str, Any],
    link: dict[str, Any],
    task: dict[str, Any],
    tracker: Tracker,
    tasks: TaskClient,
    events: Events,
    asked: RefreshIn,
) -> Found:
    """Reads the task's issue, and refreshes the task from it."""
    issue = await _read(tracker, link["ref"])
    if issue is None:
        return Found()
    found = await refresh(goal, link, task, issue, tracker, tasks, events, asked.anew, asked.person)
    if found.state == BLOCKED and task["status"] == "queued":
        await _block(task, found.waits, tasks)
    return found


async def _read(tracker: Tracker, ref: str) -> Issue | None:
    """The issue as its tracker has it now. None for one that no connected tracker has any more: its task then keeps the
    text it has, since no wait would bring the issue back.

    Raises:
        Unread: The tracker did not give it.
    """
    try:
        return await tracker.read(ref)
    except ValueError:
        return None
    except TrackerError as err:
        if err.status in (404, 410):
            return None
        raise Unread(f"Muxxy could not read the task's issue from its tracker: {str(err).rstrip('.')}.") from err


async def _block(task: dict[str, Any], waits: list[str], tasks: TaskClient) -> None:
    """Has a queued task wait for these open issues. The goal's sweep frees it once they close."""
    try:
        why = "its issue waits for another issue that is still open"
        await asyncio.to_thread(tasks.set_status, task["id"], "blocked", why, seen=Seen.of(task), waits_on=waits)
    except TaskApiError as err:
        if err.status != 409:
            raise


def _whose(task: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The link of the task's issue, and its goal."""
    ref, goal_id = task.get("external_ref"), task.get("goal_id")
    if not ref or not goal_id:
        return None, None
    with db.session(autocommit=True) as conn:
        link = store.link(conn, ref)
        return link, store.get(conn, goal_id) if link is not None and link["goal_id"] == goal_id else None


class _Words(NamedTuple):
    """The hash of the issue's words the task's text was made from (copies.issue_words), and of the ones Muxxy last wrote
    in the issue itself (own_edits.py). No row that is served has either."""

    task: str | None
    muxxy: str | None


def _words(task_id: str) -> _Words:
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT t.words, l.muxxy_words FROM tasks.task t "
            "LEFT JOIN planner.issue_link l ON l.task_id = t.id WHERE t.id = %s",
            (task_id,),
        ).fetchone()
    return _Words(*row) if row else _Words(None, None)


def _still_to_move(ref: str, events: Events) -> bool:
    """Whether the issue is where Muxxy filed it, since its move to the pick-up status failed and is tried again. Nobody
    moved it then.

    Raises:
        Unread: The list of those issues could not be read, so who moved this one is not known.
    """
    try:
        return ref in filings.waiting_refs(events)
    except Exception as err:  # noqa: BLE001 - said as what it is, whatever the event service raised
        raise Unread("Muxxy could not read which issues it still has to move.") from err


def _moved_to(ref: str) -> str:
    """The status the issue's task may start from beside its pick-up status (own_edits.py), "" when none is kept."""
    with db.session(autocommit=True) as conn:
        row = conn.execute("SELECT moved_to FROM planner.issue_link WHERE ref = %s", (ref,)).fetchone()
    return (row[0] if row else None) or ""
