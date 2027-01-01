"""What is true now and ends by itself, and what of the caller's work it affects: the one list every page's notices
are drawn from.

    GET /v1/conditions               {"conditions": [{key, kind, tone, says, since, url, label, system, affects}],
                                     "checked_at"}
    GET /v1/conditions/everywhere    the same, of what affects everything

An outage used to be a banner on every page, on Settings and Users too, where nothing it said was about the page.
Here each condition says what it affects: everything, or certain tasks, goals and repos. The console draws the ones
that affect everything on every page, and any other only on a page that shows something it affects
(console/src/components/NoticesFor.tsx). A page never decides that itself.

A new notice is a new finder in FINDERS, or in EVERYWHERE when it affects everything, and no page changes. A finder
gives the conditions of its kind that hold now. It gives each its sentence, how loud it is (`tone`, a name of
components/Notice.tsx), since when, a link when it has one, and what it affects.

When the reader's work cannot be read, what a condition affects is not known, and the first route fails. An answer that
left it out would take away notices that still hold. The console keeps the last answer when a read fails, and reads
again. The second route reads no work, so what is true of every page shows whatever became of the first.

Everyone signed in may read which systems are down. What a condition affects names only the caller's own tasks,
goals and repos (outside_work.py).

Two things true of every page have a source of their own, since they must show when the planner does not answer: the
kill switch, from the scheduler, and live updates that are down, which only the browser knows. A notice for one
person, until they close it, is a row of `planner.user_notice` (notices.py).
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI

from meta_harness import inbound, outside, spoken
from meta_harness.planner import outside_work

DOWN, TROUBLE = "outside_down", "outside_trouble"
# How loud a condition is: the tones of components/Notice.tsx a condition may have.
TONES = ("info", "quiet", "warning", "error")


@dataclass(frozen=True)
class Affects:
    """What a condition affects: everything, or these of the reader's tasks, goals and repos."""

    everything: bool = False
    tasks: tuple[str, ...] = ()
    goals: tuple[str, ...] = ()
    repos: tuple[str, ...] = ()


@dataclass(frozen=True)
class Condition:
    """One thing that is true now. key: what it is, the same at each read while it lasts. says: what a person reads.
    system: the system it is about, by its id (outside.IDS), so a page that already says a thing waits on that system
    does not say it twice; "" for none."""

    key: str
    kind: str
    tone: str
    says: str
    affects: Affects
    since: datetime | None = None
    url: str = ""
    label: str = ""
    system: str = ""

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
            "system": self.system or None,
            "affects": {
                "everything": self.affects.everything,
                "tasks": list(self.affects.tasks),
                "goals": list(self.affects.goals),
                "repos": list(self.affects.repos),
            },
        }


class Reader:
    """Whoever asks: their open work, read once however many finders ask for it, and not at all when none does."""

    def __init__(self, tasks: Any, tracker_of: outside_work.TrackerOf | None = None) -> None:
        self._tasks, self._tracker_of = tasks, tracker_of
        self._work: list[outside_work.Piece] | None = None

    async def work(self) -> list[outside_work.Piece]:
        """Every piece of the reader's open work (outside_work.pieces).

        Raises:
            inbound.NotReady: Some of it could not be read, so what a condition affects is not known.
        """
        if self._work is None:
            try:
                self._work = await asyncio.to_thread(outside_work.pieces, self._tasks, self._tracker_of)
            except outside_work.UNREAD as err:
                raise inbound.NotReady(f"the work these notices are about could not be read: {err}") from err
        return self._work


async def own_systems() -> list[Condition]:
    """Each of Muxxy's own systems that is down, such as its database: it affects everything."""
    return await _systems(ours=True, touches=lambda system: Affects(everything=True))


async def systems(reader: Reader) -> list[Condition]:
    """Each system outside Muxxy that is down, or a part of GitHub that has trouble (outside.py), with the reader's
    work it holds or that goes through it now."""
    health = await outside.health()
    if not any(not each.system.ours for each in [*health.down(), *health.troubled()]):
        return []
    work = await reader.work()
    return await _systems(ours=False, touches=lambda system: touching(work, system))


async def _systems(ours: bool, touches: Callable[[str], Affects]) -> list[Condition]:
    """The systems that are down or have trouble, Muxxy's own or the others, each with what it affects."""
    health = await outside.health()
    found = [(DOWN, each, outside.notice(each.system)) for each in health.down() if each.system.ours is ours]
    found += [
        (TROUBLE, each, outside.notice(each.system, trouble=True))
        for each in health.troubled()
        if each.system.ours is ours
    ]
    return [
        Condition(
            key=f"{kind}:{each.system.id}",
            kind=kind,
            tone="info",
            says=says,
            affects=touches(each.system.id),
            since=each.since,
            url=each.system.url,
            label=f"{each.system.name} status" if each.system.url else "",
            system=each.system.id,
        )
        for kind, each, says in found
    ]


def touching(work: list[outside_work.Piece], system: str) -> Affects:
    """What of this work an outage or trouble of the system affects."""
    touched = [piece for piece in work if piece.touched_by(system)]
    return Affects(
        tasks=tuple(sorted({piece.task for piece in touched if piece.task})),
        goals=tuple(sorted({goal for piece in touched for goal in piece.goals})),
        repos=tuple(sorted({piece.repo for piece in touched if piece.repo})),
    )


# Every kind of condition, by what finds it: those that affect certain work, and those that affect everything.
FINDERS: list[Callable[[Reader], Awaitable[list[Condition]]]] = [systems]
EVERYWHERE: list[Callable[[], Awaitable[list[Condition]]]] = [own_systems]

UNSPOKEN = spoken.Unspoken(
    "It tells each page which notices to show. GET /v1/outside says which systems are down and what each holds.",
    answered_by="GET /v1/outside",
)


def _answer(found: list[Condition]) -> dict[str, Any]:
    return {"conditions": [each.served() for each in found], "checked_at": datetime.now(UTC).isoformat()}


def register(
    app: FastAPI, operator: Callable[..., Any], tasks: Any, tracker_of: outside_work.TrackerOf | None = None
) -> None:
    """Adds the routes. tasks: the Task API client. tracker_of: gives a goal's tracker."""

    @app.get("/v1/conditions", openapi_extra=spoken.route(UNSPOKEN))
    async def conditions_now(who: str = Depends(operator)) -> dict:
        """What is true now of some of the caller's work, and of which. An empty list when nothing is."""
        reader = Reader(tasks, tracker_of)
        return _answer([condition for find in FINDERS for condition in await find(reader)])

    @app.get("/v1/conditions/everywhere", openapi_extra=spoken.route(UNSPOKEN))
    async def conditions_everywhere(who: str = Depends(operator)) -> dict:
        """What is true now and affects everything, so every page shows it. An empty list when nothing does."""
        return _answer([condition for find in EVERYWHERE for condition in await find()])
