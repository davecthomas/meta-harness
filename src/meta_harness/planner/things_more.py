"""How the newest issues, plan reviews, document reviews, updates and deploys are found (planner/things.py ROWS).

Each finder gives its things newest first, finished ones too. A goal's issues are the rows its Work tab shows. The
others have no list of their own, so the events that record them say which are newest. What an update or a review
says is its stored row's, as its page shows it: an event holds none of its words. Nothing here asks a model.

The person's own work makes every read, so they get what their pages would show them. A thing whose goal or task they
may not read, or whose goal was deleted, is left out.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Iterable
from datetime import UTC, datetime
from typing import Any

from meta_harness import errors, said, shown
from meta_harness.planner import (
    document_review,
    overview_activity,
    plan_review,
    review_run,
    splits,
    store,
    things_events,
    updates,
)
from meta_harness.tasks import performance

# The most events one page of a search holds, and the most pages one answer reads back: a person waits for it.
PAGE, PAGES = 200, 5
# What changes an issue's card: a change of the issue, or of its task's status.
MOVES = (*overview_activity.ISSUES, *overview_activity.STANDS, "task_status_changed")
NEVER = datetime.min.replace(tzinfo=UTC)


async def _back(
    source: Any, types: tuple[str, ...], *, goal: str, task: str, size: int = PAGE
) -> AsyncIterator[list[dict[str, Any]]]:
    """The newest events of these types, page after page, each newest first. Ends when there are no more, or after
    PAGES pages."""
    before = things_events.NEWEST
    for _ in range(PAGES):
        page = await things_events.newest(source, types, goal=goal, task=task, most=size, before=before)
        yield page
        if len(page) < size:
            return
        before = page[-1]["position"]


async def _named(events: Iterable[dict[str, Any]]) -> overview_activity.Records:
    """The goals and the tasks these events are about, as the Overview's Activity reads them for the same person."""
    return await asyncio.to_thread(overview_activity._records, tuple(events))


def _goal(known: overview_activity.Records, goal_id: str) -> dict[str, str]:
    """A thing's goal: its id and its title."""
    row = known.goals[goal_id]
    return {"goal_id": goal_id, "goal": store.goal_title(row["title"], row["statement"] or "")}


def _at(thing: dict[str, Any]) -> datetime:
    """When a thing last changed, to order it by. One with no time goes last, as on the Board."""
    return performance.time_of(thing["at"]) or NEVER


async def issues(source: Any, *, goal: str, task: str, which: str, most: int) -> list[dict[str, Any]]:
    """The issues whose cards changed last: a goal's, the one a task works on, or those of any goal the person reads."""
    if task and not goal:
        goal = str((await asyncio.to_thread(source.tasks.get, task)).get("goal_id") or "")
    if goal:
        known = await _named([{"payload": {"goal_id": goal}}])
        rows = await _issues_of(source, known, goal) if goal in known.goals else []
        return [one for one in rows if not task or one["task_id"] == task][:most]
    found: list[dict[str, Any]] = []
    if task:
        return found
    read: set[str] = set()
    async for page in _back(source, MOVES, goal="", task=""):
        known = await _named(page)
        for event in page:
            goal_id = _goal_id(event, known)
            if goal_id in read or goal_id not in known.goals:
                continue
            # Each next goal changed longer ago, so once enough issues changed since, no other goal has a newer one.
            if len(found) >= most and _at(found[most - 1]) >= _at({"at": event["time_utc"]}):
                return found[:most]
            read.add(goal_id)
            found = sorted([*found, *await _issues_of(source, known, goal_id)], key=_at, reverse=True)
    return found[:most]


def _goal_id(event: dict[str, Any], known: overview_activity.Records) -> str:
    """The goal an event is about: the one it names, else its task's."""
    task = known.tasks.get(event.get("task_id") or "") or {}
    return overview_activity._goal_id(event) or str(task.get("goal_id") or "")


async def _issues_of(source: Any, known: overview_activity.Records, goal_id: str) -> list[dict[str, Any]]:
    """Every issue of one goal, newest change first, each with its card's line and time, as the goal's Work tab is
    served them."""
    if source.reads.issues is None:
        raise errors.Fault("This conversation was given no way to read issues.", "Send this message to a sysadmin.")
    served = (await source.reads.issues(goal_id))["issues"]
    found = [
        {
            "id": row["ref"],
            "name": f"{splits.short(row['ref'])}: {row['title']}" if row.get("title") else splits.short(row["ref"]),
            "says": row["says"],
            "at": row.get("changed_at") or "",
            "task_id": row.get("task_id") or "",
            **_goal(known, goal_id),
        }
        for row in served
    ]
    return sorted(found, key=_at, reverse=True)


async def plan_reviews(source: Any, *, goal: str, task: str, which: str, most: int) -> list[dict[str, Any]]:
    """The reviews of goals' plans that ended last, one for each plan version reviewed."""
    return await _reviews(source, plan_review.PLAN, goal=goal, task=task, most=most)


async def document_reviews(source: Any, *, goal: str, task: str, which: str, most: int) -> list[dict[str, Any]]:
    """The reviews of goals' documents that ended last, one for each version reviewed."""
    return await _reviews(source, document_review.DOCUMENT, goal=goal, task=task, most=most)


async def _reviews(
    source: Any, subject: review_run.Subject, *, goal: str, task: str, most: int
) -> list[dict[str, Any]]:
    """The newest reviews of a subject. A version reviewed twice has one row, so it is given once, as it stands now."""
    found: dict[tuple[str, Any], dict[str, Any]] = {}
    async for page in _back(source, (review_run.finished(subject),), goal=goal, task=task, size=most):
        known = await _named(page)
        for event in page:
            payload = event["payload"]
            goal_id, version = payload["goal_id"], payload["version"]
            if (goal_id, version) in found or goal_id not in known.goals:
                continue
            review = await asyncio.to_thread(review_run.current, subject, goal_id, version=version)
            if review is None:
                continue
            of = _goal(known, goal_id)
            found[goal_id, version] = {
                "id": f"{goal_id}:{version}",
                "name": said.REVIEW_NAMES[subject.noun].format(
                    version=version, round=payload["round"], goal=of["goal"]
                ),
                "says": review["says"],
                "at": event["time_utc"],
                **of,
            }
        if len(found) >= most:
            break
    return list(found.values())[:most]


async def goal_updates(source: Any, *, goal: str, task: str, which: str, most: int) -> list[dict[str, Any]]:
    """The updates written last, each said by its headline. It reads the updates saved and never writes one, so it
    costs nothing."""
    found: list[dict[str, Any]] = []
    told: Counter[str] = Counter()
    async for page in _back(source, ("goal_update_written",), goal=goal, task=task, size=most):
        known = await _named(page)
        # A goal's updates are numbered in order, so its newest rows are those its events named so far.
        told.update(event["payload"]["goal_id"] for event in page)
        written = {
            (goal_id, row["number"]): row
            for goal_id in known.goals
            for row in await asyncio.to_thread(updates.latest, goal_id, told[goal_id])
        }
        for event in page:
            goal_id, number = event["payload"]["goal_id"], event["payload"]["number"]
            if row := written.get((goal_id, number)):
                of = _goal(known, goal_id)
                name = said.UPDATE_NAME.format(number=number, goal=of["goal"])
                found.append(
                    {"id": f"{goal_id}:{number}", "name": name, "says": row["headline"], "at": row["created_at"], **of}
                )
        if len(found) >= most:
            break
    return found[:most]


async def deploys(source: Any, *, goal: str, task: str, which: str, most: int) -> list[dict[str, Any]]:
    """The merges that went live last, as the deploy job of each one's repo said."""
    found: list[dict[str, Any]] = []
    async for page in _back(source, ("merge_checks",), goal=goal, task=task):
        live = [event for event in page if event["payload"].get("live") is True]
        known = await _named(live)
        for event in live:
            merged = known.tasks.get(event["task_id"])
            if merged is None or (merged["goal_id"] and merged["goal_id"] not in known.goals):
                continue
            name = shown.task_name(merged)
            found.append(
                {
                    "id": event["event_id"],
                    "name": name,
                    "says": said.went_live(merged["repo"]),
                    "at": event["time_utc"],
                    "task_id": merged["id"],
                    "task": name,
                    **(_goal(known, merged["goal_id"]) if merged["goal_id"] else {}),
                }
            )
        if len(found) >= most:
            break
    return found[:most]
