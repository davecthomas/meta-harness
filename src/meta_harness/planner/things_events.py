"""The newest events of some types, as a finder of things reads them (planner/things.py).

A kind with no list route is found by the events that record it. This is the one read such a finder makes, so each
asks the events service the same way and imports nothing from the table of kinds.
"""

from __future__ import annotations

import asyncio
from typing import Any

# Above any position the event log holds: reading back from it gives the newest events.
NEWEST = 2**62


class StoppedEarly(list[dict[str, Any]]):
    """The things a finder gives when it stopped before the end of the events it searches, so there may be more that fit
    than it holds (things.look)."""


async def newest(
    source: Any, types: tuple[str, ...], *, goal: str = "", task: str = "", most: int, before: int = NEWEST
) -> list[dict[str, Any]]:
    """The newest events of these types that the person may read, newest first and no more than `most`, held to one
    task or one goal when one is named. The events service does the search, so no event is read twice.

    source: what a conversation reads through (things.Source). goal, task: an id, "" for any. before: a position, for a
    finder that reads further back from the last event it was given. A conversation with no event client has none."""
    if source.events is None:
        return []
    filters = {"event_type": ",".join(types)}
    if task:
        filters["task_id"] = task
    elif goal:
        filters["goal_id"] = goal
    page = await asyncio.to_thread(lambda: source.events.read(0, most, before_position=before, **filters))
    return sorted(page.get("events") or [], key=lambda event: event["position"], reverse=True)
