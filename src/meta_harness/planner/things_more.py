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

from meta_harness import errors, passes, said
from meta_harness.planner import (
    document_review,
    plan_review,
    review_run,
    splits,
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
    return things_events.StoppedEarly(found) if len(found) < most and len(page) == size else found[:most]


async def _titles(source: Any, goal_ids: Iterable[str | None]) -> dict[str, str]:
    """The titles of the goals a page of events is about, by id, of those the person may read."""
    return await asyncio.to_thread(things_work.titles_of, source, list(goal_ids))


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
    return things_events.StoppedEarly(newest) if len(goals) > GOALS else newest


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
        titles = await _titles(source, (event["payload"]["goal_id"] for event in page))
        for event in page:
            payload = event["payload"]
            goal_id, version = payload["goal_id"], payload["version"]
            if (goal_id, version) in found or goal_id not in titles:
                continue
            review = await asyncio.to_thread(review_run.current, subject, goal_id, version=version)
            if review is None:
                continue
            found[goal_id, version] = {
                "id": f"{goal_id}:{version}",
                "name": said.REVIEW_NAMES[subject.noun].format(
                    version=version, round=payload["round"], goal=titles[goal_id]
                ),
                "says": review["says"],
                "at": event["time_utc"],
                "goal_id": goal_id,
                "goal": titles[goal_id],
            }
        if len(found) >= most:
            break
    return _given(list(found.values()), most, page, most)


async def goal_updates(source: Any, *, goal: str, task: str, which: str, most: int) -> list[dict[str, Any]]:
    """The updates written last, each said by its headline. It reads the updates saved and never writes one, so it
    costs nothing. A goal named gives its saved rows, as its page does: the event of an update carries its cost, so a
    person who reads the goal and not its spend is sent none."""
    if goal:
        known = await _titles(source, [goal])
        rows = await asyncio.to_thread(updates.latest, goal, most) if goal in known else []
        return [_update(goal, known[goal], row) for row in rows]
    found: list[dict[str, Any]] = []
    told: Counter[str] = Counter()
    page: list[dict[str, Any]] = []
    async for page in _back(source, ("goal_update_written",), goal="", task=task, size=most):
        titles = await _titles(source, (event["payload"]["goal_id"] for event in page))
        # A goal's updates are numbered in order, so its newest rows are those its events named so far.
        told.update(event["payload"]["goal_id"] for event in page)
        written = {
            (goal_id, row["number"]): row
            for goal_id in titles
            for row in await asyncio.to_thread(updates.latest, goal_id, told[goal_id])
        }
        for event in page:
            goal_id = event["payload"]["goal_id"]
            if row := written.get((goal_id, event["payload"]["number"])):
                found.append(_update(goal_id, titles[goal_id], row))
        if len(found) >= most:
            break
    return _given(found, most, page, most)


def _update(goal_id: str, title: str, row: dict[str, Any]) -> dict[str, Any]:
    """One saved update of a goal."""
    return {
        "id": f"{goal_id}:{row['number']}",
        "name": said.UPDATE_NAME.format(number=row["number"], goal=title),
        "says": row["headline"],
        "at": row["created_at"],
        "goal_id": goal_id,
        "goal": title,
    }


async def deploys(source: Any, *, goal: str, task: str, which: str, most: int) -> list[dict[str, Any]]:
    """The merges that went live last, as the deploy job of each one's repo said."""
    found, page = [], []
    async for page in _back(source, ("merge_checks",), goal=goal, task=task, size=PAGE):
        live = [event for event in page if event["payload"].get("live") is True]
        ids = sorted({str(event["task_id"]) for event in live})
        merged = {row["id"]: row for row in await asyncio.to_thread(source.tasks.of_ids, ids)} if ids else {}
        titles = await _titles(source, (row.get("goal_id") for row in merged.values()))
        for event in live:
            row = merged.get(event["task_id"])
            goal_id = str((row or {}).get("goal_id") or "")
            if row is None or (goal_id and goal_id not in titles):
                continue
            name = things_work.task_title(row)
            found.append(
                {
                    "id": f"{row['id']}/{event['payload']['merge_sha']}",
                    "name": name,
                    "says": said.went_live(row["repo"]),
                    "at": event["time_utc"],
                    "goal_id": goal_id,
                    "task_id": row["id"],
                    "goal": titles.get(goal_id, ""),
                    "task": name,
                }
            )
        if len(found) >= most:
            break
    return _given(found, most, page, PAGE)
