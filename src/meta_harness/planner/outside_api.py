"""Which systems outside Muxxy are down or have trouble, and how much of the caller's work each holds: the one
answer every page reads.

    GET /v1/outside    {"down": [{id, name, since, says, url, source, ours, held}], "trouble": [the same], "checked_at"}

`trouble` lists the parts of GitHub whose status page reports less than a full outage. Work goes on then, and only a
thing that is itself stuck waits (outside.py).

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

from meta_harness import db, outside, shown, spoken
from meta_harness.planner import needs, store
from meta_harness.run_service import base_repair
from meta_harness.supervisor import failures

log = logging.getLogger("meta_harness.planner")

# The tasks an outage can hold: every one that is not over, and a failed one, which waits for the system that
# failed it to come back (shown.of_task).
WAITING = [*shown.NOT_OVER, "failed"]


def held(tasks: Any) -> dict[str, int]:
    """How much of the caller's work each outside system holds, by system id. tasks: the Task API client, which
    lists only what the caller may see. What cannot be read counts as nothing: the list of what is down stands."""
    counts: dict[str, int] = {}

    def add(system: str | None) -> None:
        if system:
            counts[system] = counts.get(system, 0) + 1

    try:
        for task in tasks.list(WAITING, None, None):
            add(needs.held_by(task))
    except Exception as err:  # noqa: BLE001 - the systems that are down are still the answer
        log.info("the tasks an outage holds could not be counted, and are counted again at the next read: %s", err)
    try:
        with db.session(autocommit=True) as conn:
            # The goals whose work an outage can hold: every one that runs.
            goals = store.list_goals(conn, list(store.RUNNING_GOAL_STATUSES))
            repos = sorted({str(name).lower() for goal in goals for name in goal.get("repos") or []})
            for goal in goals:
                for link in store.links(conn, goal["id"]):
                    if link.get("state") == "open" and not link.get("task_id"):
                        add(failures.system_of(link) or None)
        for repo in repos:
            add(base_repair.held_by(repo))
    except Exception as err:  # noqa: BLE001 - the systems that are down are still the answer
        log.info("the issues and repos an outage holds could not be counted, and are counted again: %s", err)
    return counts


def view(
    down: list[outside.Down],
    counts: dict[str, int],
    now: datetime | None = None,
    trouble: list[outside.Down] | None = None,
) -> dict[str, Any]:
    """The endpoint's answer from the systems that are down, those that have trouble, and what each holds."""

    def row(found: outside.Down, says: Callable[[outside.System], str]) -> dict[str, Any]:
        return {
            "id": found.system.id,
            "name": found.system.name,
            "since": found.since.isoformat(),
            "says": says(found.system),
            "url": found.system.url or None,
            "source": found.source,
            "ours": found.system.ours,
            "held": counts.get(found.system.id, 0),
        }

    return {
        "down": [row(found, outside.says) for found in down],
        "trouble": [row(found, outside.says_trouble) for found in trouble or []],
        "checked_at": (now or datetime.now(UTC)).isoformat(),
    }


OUTSIDE_SPOKEN = spoken.Spoken(
    "Says which outside systems are down or have trouble, and how much of your work each holds.",
    ("which outside systems are down", "is github down", "what outside outage holds my work"),
)


def register(app: FastAPI, operator: Callable[..., Any], tasks: Any) -> None:
    """Adds the route. tasks: the Task API client."""

    @app.get("/v1/outside", openapi_extra=spoken.route(OUTSIDE_SPOKEN))
    async def outside_now(who: str = Depends(operator)) -> dict:
        """The outside systems that are down now, and those that have trouble, longest first, each with the sentence a
        person reads about it and how much of the caller's work it holds. Empty lists when all are up."""
        systems = await outside.health()
        down, trouble = systems.down(), systems.troubled()
        counts = await asyncio.to_thread(held, tasks) if down or trouble else {}
        return view(down, counts, trouble=trouble)
