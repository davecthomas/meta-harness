"""Finds the work a goal's page and a task's page show, for the table of kinds (planner/things.py): goals, plans, tasks,
runs, pull requests, checks and reviews, each newest first and finished or not.

Each finder takes what things.Finder says and gives things.Thing dicts. Goals, tasks and runs come from the reads a page
makes. The rest come from the events that record them, and a sentence the Overview's activity already says keeps its
words (planner/overview_activity.py).
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from meta_harness import code_hosts, passes, said, shown
from meta_harness.planner import goal_moves, membership, overview_activity, store, things_events
from meta_harness.planner import user_activity
from meta_harness.tasks import client, performance

type Thing = dict[str, Any]
# What an event records, as a thing, or None for an event that records none a person is told of. The titles are of what
# the events belong to, by id: an event of a task or a goal that is not among them is of no one's the person may see.
type Take = Callable[[dict[str, Any], dict[str, str]], Thing | None]
type Titles = Callable[[list[dict[str, Any]]], dict[str, str]]

# The words a goal is narrowed by besides its type (goal_types.TYPES).
OPEN, ENDED = "open", "ended"
# What each event of a pull request leaves it, the words one is narrowed by.
PULL_STATES = {
    user_activity.CREATION: "opened",
    "pull_request_merged": "merged",
    "pull_request_closed": "closed",
}
HEAD_CHECKS, MERGE_CHECKS = "pull_request_checks", "merge_checks"
# How a commit's checks end. Any other record is of no outcome: they still run, a newer commit has them, or none ran.
OUTCOMES = ("passed", "failed", "stopped")
REVIEWED = "pull_request_reviewed"
SAVED, APPROVED = "plan_saved", "plan_approved"
# How many events one read asks for: a thing has several, and some record nothing a person is told of. A search for only
# the closed pull requests, say, passes over the rest, so each of its reads asks for more.
EVENTS_PER_READ, EVENTS_PER_NARROWED_READ = 100, 500
# How many goals one read asks for while it looks for the last one that started.
GOALS_PER_READ = 25
# The most reads one search makes, since a person waits on the answer: the newest 1,000 events, or 5,000 when narrowed.
READS_MOST = 10


def _moment(at: Any) -> datetime:
    """A time as a service wrote it, to order by. One that does not read as a time is the oldest."""
    found = performance.time_of(at)
    if found is None:
        return datetime.min.replace(tzinfo=UTC)
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _newest(things: list[Thing], most: int) -> list[Thing]:
    return sorted(things, key=lambda one: _moment(one["at"]), reverse=True)[:most]


def _of(what: str, title: str) -> str:
    """What a part is called: with the title of what it belongs to, when the read did not name that one alone."""
    return f"{what} of {title}" if title else what


async def _goal_of(source: Any, goal: str, task: str) -> str:
    """The goal a search is held to: the one named, else the named task's. "" for none."""
    if goal or not task:
        return goal
    return str((await asyncio.to_thread(source.tasks.get, task)).get("goal_id") or "")


# Goals.


def goal_rows(source: Any, most: int, sort: str = "started", **asked: Any) -> list[dict[str, Any]]:
    """The person's goals as the goal list orders and gives them, ended ones too: the one that started last first, and
    no more than `most`. One that has not started counts from when it was created. asked: the list's own filters and
    offset (goals_page in planner/service.py). A conversation given no such read has none."""
    read = source.reads.goal_page
    return read(limit=most, sort=sort, descending=True, **asked)["goals"] if read is not None else []


def last_started(source: Any) -> dict[str, Any] | None:
    """The goal that started last. The list holds a goal that has not started by when it was created, so those are
    passed over, a page at a time."""
    offset = 0
    while True:
        rows = goal_rows(source, GOALS_PER_READ, offset=offset)
        began = next((row for row in rows if row.get("started_at")), None)
        if began is not None or len(rows) < GOALS_PER_READ:
            return began
        offset += GOALS_PER_READ


def last_created(source: Any) -> dict[str, Any] | None:
    """The goal that was created last."""
    return next(iter(goal_rows(source, 1, "created")), None)


def goal_title(row: dict[str, Any]) -> str:
    return store.goal_title(row.get("title"), str(row.get("statement") or ""))


def goal_thing(row: dict[str, Any]) -> Thing:
    """One goal: that it started, or was created when it has not, at that time, then where it stands now."""
    title, started = goal_title(row), row.get("started_at")
    stands = str(((row.get("standing") or {}).get("said") or {}).get("text") or "")
    began = (
        f"{title}{overview_activity.STATUS['running'][1]}"
        if started
        else f"{overview_activity.GOALS['goal_created']}{title}."
    )
    return {
        "id": str(row["id"]),
        "name": title,
        "says": f"{began} {said.first(stands)}".rstrip(),
        "at": started or row.get("created_at"),
        "goal_id": str(row["id"]),
        "task_id": "",
    }


def _narrowed(which: str) -> dict[str, Any]:
    """The goal list's own filter for a word goals are narrowed by: open, ended, or a type's name."""
    statuses = {OPEN: store.OPEN_GOAL_STATUSES, ENDED: goal_moves.ENDED}.get(which)
    if statuses is not None:
        return {"statuses": list(statuses)}
    return {"of_type": which} if which else {}


async def goals(source: Any, *, goal: str = "", task: str = "", which: str = "", most: int) -> list[Thing]:
    """The person's goals by when each started, else when it was created. task: only the task's own goal."""
    only = await _goal_of(source, goal, task)
    if task and not only:
        return []
    held = {"ids": [only]} if only else {}
    rows = await asyncio.to_thread(lambda: goal_rows(source, most, **held, **_narrowed(which)))
    return [goal_thing(row) for row in rows]


# Tasks.


# What the Overview says of a task whose run has stopped, by its status. That a task started is said only for the
# moment it did: where a task that still runs stands is its stage.
STOPPED_SAYS = {status: words for status, (mark, words) in overview_activity.STATUS.items() if mark != "run"}


def task_rows(source: Any) -> list[dict[str, Any]]:
    """Every task of the person's that the Tasks page lists, which leaves out a deploy's smoke tasks, for a time the
    page has no order by: when each started, or was created."""
    return [row for row in source.tasks.list(None, None, None) if row.get("task_type") != performance.SMOKE]


def task_title(row: dict[str, Any]) -> str:
    return str(row.get("title") or "") or shown.task_name(row, "")


def task_thing(row: dict[str, Any]) -> Thing:
    """One task: where it stands, by when its status last changed, which the Tasks page calls Last updated."""
    title, stage, status = task_title(row), shown.stage(row), str(row.get("status") or "")
    return {
        "id": str(row["id"]),
        "name": title,
        "says": f"{title}{STOPPED_SAYS.get(status) or said.TASK_STANDS[stage]}",
        "at": row.get("status_changed_at") or row.get("updated_at") or row.get("created_at"),
        "goal_id": str(row.get("goal_id") or ""),
        "task_id": str(row["id"]),
        # What a count of a goal's tasks reads (talk_tools.goal).
        "stage": stage,
    }


async def tasks(source: Any, *, goal: str = "", task: str = "", which: str = "", most: int) -> list[Thing]:
    """The person's tasks by when each one's status last changed, as the Tasks page orders them. goal: only the goal's
    current work, so as many are read as a page holds, since a task whose issue left the goal is passed over."""
    if task:
        one = task_thing(await asyncio.to_thread(source.tasks.get, task))
        return [one] if which in ("", one["stage"]) else []
    asked = client.PAGE if goal else most
    page = await asyncio.to_thread(source.tasks.newest, asked, goal_id=goal or None, stage=which or None)
    rows = await asyncio.to_thread(membership.current, page["tasks"]) if goal else page["tasks"]
    return [task_thing(row) for row in rows[:most]]


async def current_tasks(source: Any, goal: str) -> list[Thing]:
    """All of a goal's current work, newest first, for an answer that counts it."""
    rows = await asyncio.to_thread(membership.current, await asyncio.to_thread(source.tasks.list, None, goal, None))
    return _newest([task_thing(row) for row in rows], len(rows))


def by_stage(found: list[Thing]) -> dict[str, int]:
    """How many of these tasks are at each stage."""
    return dict(Counter(one["stage"] for one in found))


# Runs.


def _run(entry: dict[str, Any], task: str, title: str) -> Thing:
    return {
        "id": str(entry.get("run_id") or f"{task}:{entry.get('attempt')}"),
        "name": _of(f"Attempt {entry.get('attempt')}", title),
        "says": said.run_ended(str(entry.get("decision") or ""), entry.get("why")),
        "at": entry.get("ended_at"),
        "goal_id": "",
        "task_id": task,
        "task": title,
    }


async def runs(source: Any, *, goal: str = "", task: str = "", which: str = "", most: int) -> list[Thing]:
    """The runs that ended, by when each did, as the Attempts tab reads them. They are read a task at a time, so with no
    task named they are those of the tasks whose status changed last, as a run's end moves its task on."""
    read = source.reads.attempts if source.reads is not None else None
    if read is None:
        return []
    of = [{"id": task, "name": ""}] if task else await tasks(source, goal=goal, most=most)
    answers = await passes.together(*(asyncio.to_thread(read, one["id"]) for one in of))
    found = [
        _run(entry, one["id"], one["name"])
        for one, entries in zip(of, answers, strict=True)
        # Newest first, so of two that ended together the later one leads.
        for entry in reversed(entries)
    ]
    return _newest(found, most)


# What is found by its events.


async def _recorded(
    source: Any, types: tuple[str, ...], take: Take, titles: Titles, *, goal: str, task: str, which: str, most: int
) -> list[Thing]:
    """The newest things these events record, each once, as its newest record by when it happened says it. It reads
    further back until it has `most`, since several events can record one thing and some record none. A search that made
    READS_MOST reads gives what it has as things_events.StoppedEarly."""
    found: dict[str, Thing] = {}
    before, page = things_events.NEWEST, EVENTS_PER_NARROWED_READ if which else EVENTS_PER_READ
    fits: list[Thing] = []
    for _ in range(READS_MOST):
        events = await things_events.newest(source, types, goal=goal, task=task, most=page, before=before)
        known = await asyncio.to_thread(titles, events)
        for event in events:
            one = take(event, known)
            if one is None:
                continue
            had = found.get(one["id"])
            # An opening can be recorded after the merge it came before.
            if had is None or _moment(one["at"]) > _moment(had["at"]):
                found[one["id"]] = one
        fits = [one for one in found.values() if not which or one.get("state") == which]
        if len(fits) >= most or len(events) < page:
            return _newest(fits, most)
        before = events[-1]["position"]
    return things_events.StoppedEarly(_newest(fits, most))


def _task_titles(source: Any, task: str) -> Titles:
    """The titles of the tasks some events are about, as the person may read them. A search held to one task gives that
    one no title, since whoever asked named it."""

    def titles(events: list[dict[str, Any]]) -> dict[str, str]:
        if task:
            return {task: ""}
        ids = sorted({str(event["task_id"]) for event in events if event.get("task_id")})
        rows = source.tasks.of_ids(ids) if ids else []
        return {str(row["id"]): task_title(row) for row in rows if row.get("task_type") != performance.SMOKE}

    return titles


def _part(event: dict[str, Any], known: dict[str, str], id: str, name: str, says: str) -> Thing | None:
    """A thing that belongs to the event's task, at the event's time, or None when the person may not read the task."""
    task = str(event.get("task_id") or "")
    if task not in known:
        return None
    return {
        "id": f"{task}/{id}",
        "name": _of(name, known[task]),
        "says": says,
        "at": event.get("time_utc"),
        "goal_id": "",
        "task_id": task,
        "task": known[task],
    }


def _pull(event: dict[str, Any], known: dict[str, str]) -> Thing | None:
    """A pull request as the Overview's activity names it and says what happened to it, at the code host's own time."""
    kind, url = event["event_type"], str(event["payload"].get("pr_url") or "")
    link, at = overview_activity._pull(url), overview_activity._when(event)
    if link is None or at is None:
        return None
    says = f"{link['label']}{overview_activity.PULLS[kind][1]}"
    one = _part(event, known, code_hosts.pull_key(url), link["label"], says)
    return one and {**one, "at": at.isoformat(), "state": PULL_STATES[kind]}


async def pull_requests(source: Any, *, goal: str = "", task: str = "", which: str = "", most: int) -> list[Thing]:
    """The tasks' pull requests by when each was opened, merged or closed, whichever came last."""
    titles = _task_titles(source, task)
    return await _recorded(source, tuple(PULL_STATES), _pull, titles, goal=goal, task=task, which=which, most=most)


def _checks(event: dict[str, Any], known: dict[str, str]) -> Thing | None:
    """How a commit's checks ended, or None when its record gives no outcome."""
    payload, merged = event["payload"], event["event_type"] == MERGE_CHECKS
    state, stopped = payload.get("state"), payload.get("stopped") or []
    if state not in OUTCOMES:
        return None
    if merged and stopped and state == "passed":
        # A merge commit's stopped checks are the default branch's to start again, so its record says the rest passed.
        state = "stopped"
    counted = {"found": "inherited" if payload.get("inherited") else "passed"}
    if state == "failed":
        on = {"pr": "the default branch"} if merged else {}
        says = said.happened("fixing_checks", {**on, "checks": payload.get("failed") or []})
    elif state == "stopped":
        keys = ("name", "stop", "reason", "limit_seconds")
        each = [SimpleNamespace(**{key: check.get(key) for key in keys}) for check in stopped]
        says = said.happened("checks_started", said.started_facts(each))
    else:
        says = said.next_of("merged", counted) if merged else said.happened("reviewing", counted)
    commit = str(payload.get("merge_sha") or payload.get("head_sha") or "")
    return _part(event, known, commit, "Checks after the merge" if merged else "Checks", says)


async def checks(source: Any, *, goal: str = "", task: str = "", which: str = "", most: int) -> list[Thing]:
    """The checks of each commit by when they ended: a pull request's, and those after its merge."""
    titles, types = _task_titles(source, task), (HEAD_CHECKS, MERGE_CHECKS)
    return await _recorded(source, types, _checks, titles, goal=goal, task=task, which=which, most=most)


def _review(event: dict[str, Any], known: dict[str, str]) -> Thing | None:
    payload = event["payload"]
    at, verdict = int(payload["round"]), str(payload.get("verdict") or "")
    says = said.review_found(at, verdict, int(payload.get("findings") or 0))
    return _part(event, known, str(at), f"Review {at}", says)


async def reviews(source: Any, *, goal: str = "", task: str = "", which: str = "", most: int) -> list[Thing]:
    """Each round of the tasks' reviews by when it was posted."""
    titles = _task_titles(source, task)
    return await _recorded(source, (REVIEWED,), _review, titles, goal=goal, task=task, which=which, most=most)


# Plans.


def _plan(event: dict[str, Any], known: dict[str, str]) -> Thing | None:
    """A version of a goal's plan: approved, in the words of the Overview's activity, or saved. A goal with no title is
    the one the search was held to."""
    payload = event["payload"]
    goal, version = str(payload.get("goal_id") or ""), int(payload["version"])
    if goal not in known:
        return None
    approved = overview_activity.GOALS[APPROVED]
    return {
        "id": f"{goal}/{version}",
        "name": _of(f"Version {version} of the plan", known[goal]),
        "says": f"{approved}{known[goal] or 'this goal'}."
        if event["event_type"] == APPROVED
        else said.plan_saved(version),
        "at": event.get("time_utc"),
        "goal_id": goal,
        "task_id": "",
        "goal": known[goal],
    }


def _goal_titles(source: Any) -> Titles:
    """The titles of the goals some events are about, as the person may read them."""

    def titles(events: list[dict[str, Any]]) -> dict[str, str]:
        ids = sorted({str(event["payload"]["goal_id"]) for event in events if event["payload"].get("goal_id")})
        return {str(row["id"]): goal_title(row) for row in goal_rows(source, len(ids), ids=ids)} if ids else {}

    return titles


async def plans(source: Any, *, goal: str = "", task: str = "", which: str = "", most: int) -> list[Thing]:
    """The versions of the goals' plans by when each was saved or approved. task: only its goal's. A search held to one
    goal gives it no title, as _task_titles gives a named task none, so nothing is read for one."""
    only = await _goal_of(source, goal, task)
    if task and not only:
        return []
    titles: Titles = (lambda events: {only: ""}) if only else _goal_titles(source)
    return await _recorded(source, (SAVED, APPROVED), _plan, titles, goal=only, task="", which=which, most=most)
