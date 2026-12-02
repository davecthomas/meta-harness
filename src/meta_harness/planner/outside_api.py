"""Which systems outside Muxxy are down, and how much of the caller's work each holds: the one answer every
page reads.

    GET /v1/outside    {"down": [{id, name, since, says, url, source, ours, held}], "checked_at"}

A page that shows a task, a goal or a repo held by an outage reads the system's sentence (`says`) from here, so
no page works out for itself whether GitHub Actions or a model provider is down, or words it its own way
(meta_harness/outside.py holds the registry and the sentences). Every signed-in user may read it. `held` counts
only what the caller can see: their tasks that wait on the system, their queued tasks the scheduler holds for
it, their goals' issues held for it and their goals' repos whose default-branch checks it holds.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI

from meta_harness import db, outside
from meta_harness.planner import store
from meta_harness.run_service import base_repair
from meta_harness.supervisor.rules import WAITS_ON_OUTSIDE

log = logging.getLogger("meta_harness.planner")

# The goals whose work an outage can hold: every one that is not over.
OPEN = ("planning", "active", "stalled", "budget_exhausted")
# The tasks an outage can hold: every one that has not ended.
WAITING = ["queued", "blocked", "running", "taken_over", "ready", "review_unresolved", "failed"]


def held(tasks: Any) -> dict[str, int]:
    """How much of the caller's work each outside system holds, by system id. tasks: the Task API client, which
    lists only what the caller may see. What cannot be read counts as nothing: the list of what is down stands."""
    counts: dict[str, int] = {}

    def add(system: str | None) -> None:
        if system:
            counts[system] = counts.get(system, 0) + 1

    try:
        for task in tasks.list(WAITING, None, None):
            standing = task.get("standing") or {}
            if standing.get("situation") == WAITS_ON_OUTSIDE:
                add(standing.get("system") or standing.get("outside"))
            elif (task.get("held") or {}).get("kind") == "outside":
                add(((task.get("held") or {}).get("detail") or {}).get("system"))
    except Exception as err:  # noqa: BLE001 - the systems that are down are still the answer
        log.info("the tasks an outage holds could not be counted, and are counted again at the next read: %s", err)
    try:
        with db.connect(autocommit=True) as conn:
            goals = store.list_goals(conn, list(OPEN))
            repos = sorted({str(name).lower() for goal in goals for name in goal.get("repos") or []})
            for goal in goals:
                for link in store.links(conn, goal["id"]):
                    if link.get("state") == "open" and not link.get("task_id"):
                        marked = outside.marked(link.get("held_reason"))
                        add(marked.id if marked else None)
        for repo in repos:
            add(base_repair.held_by(repo))
    except Exception as err:  # noqa: BLE001 - the systems that are down are still the answer
        log.info("the issues and repos an outage holds could not be counted, and are counted again: %s", err)
    return counts


def view(down: list[outside.Down], counts: dict[str, int], now: datetime | None = None) -> dict[str, Any]:
    """The endpoint's answer from the systems that are down and what each holds."""
    return {
        "down": [
            {
                "id": found.system.id,
                "name": found.system.name,
                "since": found.since.isoformat(),
                "says": outside.says(found.system),
                "url": found.system.url or None,
                "source": found.source,
                "ours": found.system.ours,
                "held": counts.get(found.system.id, 0),
            }
            for found in down
        ],
        "checked_at": (now or datetime.now(UTC)).isoformat(),
    }


def register(app: FastAPI, operator: Callable[..., Any], tasks: Any) -> None:
    """Adds the route. tasks: the Task API client."""

    @app.get("/v1/outside")
    async def outside_now(who: str = Depends(operator)) -> dict:
        """The outside systems that are down now, longest first, each with the sentence a person reads about it
        and how much of the caller's work it holds. An empty list when all are up."""
        down = await outside.down()
        counts = await asyncio.to_thread(held, tasks) if down else {}
        return view(down, counts)
