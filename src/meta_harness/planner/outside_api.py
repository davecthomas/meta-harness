"""Which systems outside Muxxy are down or have trouble, and how much of the caller's work each holds: the one
answer every page reads.

    GET /v1/outside    {"down": [{id, name, since, says, url, source, ours, held}], "trouble": [the same], "checked_at"}

`trouble` lists the parts of GitHub whose status page reports less than a full outage. Work goes on then, and only a
thing that is itself stuck waits (outside.py).

A page that shows a task, a goal or a repo held by an outage reads the system's sentence (`says`) from here, so
no page works out for itself whether GitHub Actions or a model provider is down, or words it its own way
(meta_harness/outside.py holds the registry and the sentences). Every signed-in user may read it. `held` counts
only what the caller can see: their tasks that wait on the system, their queued tasks the scheduler holds for
it, their goals' issues held for it and their goals' repos whose default-branch checks it holds. It is null when
that work could not be read: which systems are down is still the answer.
"""

import asyncio
import logging
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI

from meta_harness import outside, spoken
from meta_harness.planner import outside_work


log = logging.getLogger("meta_harness.planner")


def held(tasks: Any) -> dict[str, int] | None:
    """How much of the caller's work each outside system holds, by system id (outside_work.pieces). None when the work
    could not be read."""
    try:
        return dict(Counter(piece.held for piece in outside_work.pieces(tasks) if piece.held))
    except outside_work.UNREAD as err:
        log.info("the work an outage holds could not be read, and is read again at the next read: %s", err)
        return None


def view(
    down: list[outside.Down],
    counts: dict[str, int] | None,
    now: datetime | None = None,
    trouble: list[outside.Down] | None = None,
) -> dict[str, Any]:
    """The endpoint's answer from the systems that are down, those that have trouble, and what each holds. counts:
    None when that could not be read."""

    def row(found: outside.Down, says: Callable[[outside.System], str]) -> dict[str, Any]:
        return {
            "id": found.system.id,
            "name": found.system.name,
            "since": found.since.isoformat(),
            "says": says(found.system),
            "url": found.system.url or None,
            "source": found.source,
            "ours": found.system.ours,
            "held": None if counts is None else counts.get(found.system.id, 0),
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
