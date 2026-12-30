"""What is true now and ends by itself, and what of the caller's work it affects: the one list every page's notices
are drawn from.

    GET /v1/conditions    {"conditions": [{key, kind, tone, says, since, url, label, affects}], "checked_at"}

An outage used to be a banner on every page, on Settings and Users too, where nothing it said was about the page.
Here each condition says what it affects: everything, or certain tasks, goals and repos. The console draws the ones
that affect everything on every page, and any other only on a page that shows something it affects
(console/src/components/NoticesFor.tsx). A page never decides that itself.

A new notice is a new finder in FINDERS, and no page changes. A finder gives the conditions of its kind that hold
now. It gives each its sentence, how loud it is (`tone`, a name of components/Notice.tsx), since when, a link when it
has one, and what it affects.

Everyone signed in may read which systems are down. What a condition affects names only the caller's own tasks,
goals and repos (outside_work.py).

Two things true of every page have a source of their own, since they must show when the planner does not answer: the
kill switch, from the scheduler, and live updates that are down, which only the browser knows. A notice for one
person, until they close it, is a row of `planner.user_notice` (notices.py).
"""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI

from meta_harness import outside, spoken
from meta_harness.planner import outside_work

DOWN, TROUBLE = "outside_down", "outside_trouble"
# How loud a condition is: the tones of components/Notice.tsx a condition may have.
TONES = ("info", "quiet", "warning", "error")


@dataclass(frozen=True)
class Affects:
    """What a condition affects: everything, or how many pieces of work of each of these tasks, goals and repos.
    count: how many pieces of the reader's work in all, each once however many goals it is part of."""

    everything: bool = False
    count: int = 0
    tasks: dict[str, int] = field(default_factory=dict)
    goals: dict[str, int] = field(default_factory=dict)
    repos: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Condition:
    """One thing that is true now. key: what it is, the same at each read while it lasts. says: what a person reads."""

    key: str
    kind: str
    tone: str
    says: str
    affects: Affects
    since: datetime | None = None
    url: str = ""
    label: str = ""

    def __post_init__(self) -> None:
        if self.tone not in TONES:
            raise ValueError(f"the condition {self.key} has the tone {self.tone!r}, not one of {', '.join(TONES)}")

    def served(self) -> dict[str, Any]:
        """The condition as the console reads it."""
        return {
            "key": self.key,
            "kind": self.kind,
            "tone": self.tone,
            "says": self.says,
            "since": self.since.isoformat() if self.since else None,
            "url": self.url or None,
            "label": self.label or None,
            "affects": {
                "everything": self.affects.everything,
                "count": self.affects.count,
                "tasks": self.affects.tasks,
                "goals": self.affects.goals,
                "repos": self.affects.repos,
            },
        }


class Reader:
    """Whoever asks: their open work, read once however many finders ask for it, and not at all when none does."""

    def __init__(self, tasks: Any) -> None:
        self._tasks = tasks
        self._work: list[outside_work.Piece] | None = None

    async def work(self) -> list[outside_work.Piece]:
        """Every piece of the reader's open work (outside_work.pieces)."""
        if self._work is None:
            self._work = await asyncio.to_thread(outside_work.pieces, self._tasks)
        return self._work


async def systems(reader: Reader) -> list[Condition]:
    """Each system outside Muxxy that is down, or a part of GitHub that has trouble (outside.py). One of Muxxy's own,
    such as its database, affects everything. Any other affects the work it holds or that goes through it now."""
    health = await outside.health()
    found = [(DOWN, each, outside.says(each.system)) for each in health.down()]
    found += [(TROUBLE, each, outside.says_trouble(each.system)) for each in health.troubled()]
    work = await reader.work() if any(not each.system.ours for _, each, _ in found) else []
    return [
        Condition(
            key=f"{kind}:{each.system.id}",
            kind=kind,
            tone="info",
            says=says,
            affects=Affects(everything=True) if each.system.ours else touching(work, each.system.id),
            since=each.since,
            url=each.system.url,
            label=f"{each.system.name} status" if each.system.url else "",
        )
        for kind, each, says in found
    ]


def touching(work: list[outside_work.Piece], system: str) -> Affects:
    """What of this work an outage or trouble of the system affects."""
    tasks: Counter[str] = Counter()
    goals: Counter[str] = Counter()
    repos: Counter[str] = Counter()
    touched = [piece for piece in work if piece.touched_by(system)]
    for piece in touched:
        if piece.task:
            tasks[piece.task] += 1
        if piece.repo:
            repos[piece.repo] += 1
        goals.update(piece.goals)
    return Affects(count=len(touched), tasks=dict(tasks), goals=dict(goals), repos=dict(repos))


# Every kind of condition, by what finds it.
FINDERS: list[Callable[[Reader], Awaitable[list[Condition]]]] = [systems]


async def now(tasks: Any) -> list[Condition]:
    """The conditions that hold now, with what each affects of the caller's work. tasks: the Task API client."""
    reader = Reader(tasks)
    return [condition for find in FINDERS for condition in await find(reader)]


def register(app: FastAPI, operator: Callable[..., Any], tasks: Any) -> None:
    """Adds the route. tasks: the Task API client."""

    @app.get(
        "/v1/conditions",
        openapi_extra=spoken.route(
            spoken.Unspoken("It says where each page shows a notice. GET /v1/outside answers which systems are down.")
        ),
    )
    async def conditions_now(who: str = Depends(operator)) -> dict:
        """What is true now and what of the caller's work it affects. An empty list when nothing is."""
        found = await now(tasks)
        return {"conditions": [each.served() for each in found], "checked_at": datetime.now(UTC).isoformat()}
