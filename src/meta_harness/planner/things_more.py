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

from meta_harness import errors, passes, said, shown
from meta_harness.planner import (
    document_review,
    overview_activity,
    plan_review,
    review_run,
    splits,
    store,
    things_events,
    things_work,
    updates,
)
from meta_harness.tasks import performance

# How many events a page of a search for deploys holds, since few merges went live, and the most pages one answer reads
# back: a person waits for it.
PAGE, PAGES = 200, 5
# The most goals whose issues are read when the person names none. Each goal's read asks the task service, the event
# service and sometimes its tracker.
GOALS = 5
NEVER = datetime.min.replace(tzinfo=UTC)


class Cut(list[dict[str, Any]]):
    """What a finder gives when it stopped before it had looked everywhere, so there may be more than these. `look`
    says so (planner/things.py)."""


async def _back(
    source: Any, types: tuple[str, ...], *, goal: str, task: str, size: int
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


def _given(found: list[dict[str, Any]], most: int, page: list[dict[str, Any]], size: int) -> list[dict[str, Any]]:
    """What a search of events gives. page, size: the last page it read and how many that could hold. A full one that
    left the search short means that it stopped at PAGES pages with events still unread."""
    return Cut(found) if len(found) < most and len(page) == size else found[:most]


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
    """The issues whose cards changed last: a goal's, the one a task works on, or those of the goals the person started
    last. No list holds every goal's issues, so with no goal named it reads GOALS goals and says when there are others."""
    only = await things_work.goal_of(source, goal, task)
    if task and not only:
        return []
    ids = [only] if only else None
    goals = await asyncio.to_thread(lambda: things_work.goal_rows(source, GOALS + 1, ids=ids))
    served = await passes.together(*(_issues_of(source, row) for row in goals[:GOALS]))
    found = [one for each in served for one in each if not task or one["task_id"] == task]
    newest = sorted(found, key=_at, reverse=True)[:most]
    return Cut(newest) if len(goals) > GOALS else newest


async def _issues_of(source: Any, goal: dict[str, Any]) -> list[dict[str, Any]]:
    """Every issue of one goal, each with its card's line and time, as the goal's Work tab is served them."""
    if source.reads.issues is None:
        raise errors.Fault("This conversation was given no way to read issues.", "Send this message to a sysadmin.")
    of = {"goal_id": str(goal["id"]), "goal": things_work.goal_title(goal)}
    return [
        {
            "id": row["ref"],
            "name": f"{splits.short(row['ref'])}: {row['title']}" if row.get("title") else splits.short(row["ref"]),
            "says": row["says"],
            "at": row.get("changed_at") or "",
            "task_id": row.get("task_id") or "",
            **of,
        }
        for row in (await source.reads.issues(of["goal_id"]))["issues"]
    ]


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
    page: list[dict[str, Any]] = []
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
    return _given(list(found.values()), most, page, most)


async def goal_updates(source: Any, *, goal: str, task: str, which: str, most: int) -> list[dict[str, Any]]:
    """The updates written last, each said by its headline. It reads the updates saved and never writes one, so it
    costs nothing."""
    found: list[dict[str, Any]] = []
    told: Counter[str] = Counter()
    page: list[dict[str, Any]] = []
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
    return _given(found, most, page, most)


async def deploys(source: Any, *, goal: str, task: str, which: str, most: int) -> list[dict[str, Any]]:
    """The merges that went live last, as the deploy job of each one's repo said."""
    found, page = [], []
    async for page in _back(source, ("merge_checks",), goal=goal, task=task, size=PAGE):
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
    return _given(found, most, page, PAGE)
