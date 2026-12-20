# Created by the meta-harness in run t-d9ba4e7a94fb:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""An answer kept by what was asked and who may see it, built once when several ask together.

A route that is slow to build keeps its answer here instead of in a cache of its own. The answer is dropped by
the kinds of change it names (`CHANGES` in `events/types.py`), and a service hears those kinds from the event
stream with `follow`, one turn of a pass `passes.every` repeats. An event the service records itself drops them
at once (`recorded`, which the event client calls), so the person who made the change reads it on their next
read. An answer with a time limit of its own
(`seconds`) is served until that limit, whether or not the stream was read: the limit says how old it may be.
An answer with no limit that names an event's kind is served only while the stream was read in the last
STALE_SECONDS, so it is never older than the store. The first read of the stream, at start and after it could
not be read, drops everything kept before it, since a change may have been missed.

Who may see an answer is part of its key (`audience`): an answer kept for an admin is never served to a user,
one kept for a user is never served to another, and one kept for a person in one role is never served to them in
another. An error is never kept, and a build that raises tells every
caller that waited for it. A caller that asks for it (`last_good`) also keeps the last answer built as the last
good one, which drops and clears leave in place for that many seconds. The error still reaches the caller, which
may serve the last good answer in its place (`last`) when the failure is outside Muxxy, such as the code host's.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from meta_harness import access_levels, owners
from meta_harness.events.types import CHANGES

log = logging.getLogger(__name__)

T = TypeVar("T")

# The most answers one set keeps; past it, the one asked for longest ago goes first.
KEPT_ANSWERS = 256
# How often a service reads the stream for the changes that drop what it keeps.
EVERY_SECONDS = 2.0
# An answer with no time limit that names an event's kind is served only while the stream was read this recently.
STALE_SECONDS = 30.0
EVENTS_PER_READ = 500
# The kinds an event can change. Any other name an answer gives is dropped by its owner alone.
EVENT_KINDS = frozenset(kind for kinds in CHANGES.values() for kind in kinds)


def audience(role: str, who: str) -> str:
    """Who may see an answer, by the role of who asks (access_levels.ROLES): one answer for a sysadmin whose work
    reads every goal (owners.reads_every_goal), and one for each other person in each role, since what each reads is
    their own and what their role lets them read. A sysadmin's change or list reads less than their reads of one
    goal, so it is theirs alone, never the answer their reads are served. A user made a Muxxy dev reads fresh answers
    at once."""
    if role == access_levels.ADMIN:
        return "admin" if owners.reading() else f"admin:{who}"
    return f"dev:{who}" if role == access_levels.MUXXY_DEV else f"own:{who}"


@dataclass
class _Entry:
    value: Any
    kinds: frozenset[str]
    expires: float | None


@dataclass
class _Flight:
    """A build in progress, which callers who ask meanwhile wait for."""

    done: threading.Event = field(default_factory=threading.Event)
    value: Any = None
    error: BaseException | None = None
    waiting: asyncio.Future | None = None


class Answers:
    """One set of kept answers, such as the cost routes' or a service's checks."""

    def __init__(self, limit: int = KEPT_ANSWERS) -> None:
        self._limit = limit
        self._entries: OrderedDict[tuple, _Entry] = OrderedDict()
        # The last good answer for each audience and key, with the time it stops standing in for a failed build.
        self._last: OrderedDict[tuple, tuple[Any, float]] = OrderedDict()
        self._flights: dict[tuple, _Flight] = {}
        self._clears = 0
        self._bumps: dict[str, int] = {}
        self._lock = threading.Lock()
        _sets.add(self)

    def _fresh(self, entry: _Entry) -> bool:
        """Whether a kept answer may be served: until its own time limit, or, with none, while no change it names
        can have been missed."""
        if entry.expires is not None:
            return time.monotonic() < entry.expires
        return not (entry.kinds & EVENT_KINDS) or heard_recently()

    def _stamp(self, kinds: tuple[str, ...]) -> tuple[int, tuple[int, ...]]:
        """What a build checks at the end: the clear count and the drop count of each kind it names."""
        return self._clears, tuple(self._bumps.get(kind, 0) for kind in kinds)

    def _look(self, key: tuple) -> _Entry | None:
        entry = self._entries.get(key)
        if entry is None or not self._fresh(entry):
            self._entries.pop(key, None)
            return None
        self._entries.move_to_end(key)
        return entry

    def _put(
        self,
        key: tuple,
        value: Any,
        kinds: frozenset[str],
        seconds: float | Callable[[Any], float] | None,
        stamp: tuple[int, tuple[int, ...]],
        last: tuple,
        last_good: float | None,
    ) -> None:
        """Keep a built answer, unless a clear or a drop of one of its kinds came while it was built. With
        `last_good`, it is the last good answer either way: it is newer than the one it replaces."""
        lasts = seconds(value) if callable(seconds) else seconds
        with self._lock:
            if last_good is not None:
                self._last[last] = (value, time.monotonic() + last_good)
                self._last.move_to_end(last)
                while len(self._last) > self._limit:
                    self._last.popitem(last=False)
            if stamp != self._stamp(tuple(sorted(kinds))):
                return
            self._entries[key] = _Entry(value, kinds, None if lasts is None else time.monotonic() + lasts)
            while len(self._entries) > self._limit:
                self._entries.popitem(last=False)

    def answer(
        self,
        key: tuple,
        who: str,
        build: Callable[[], tuple[T, bool]],
        kinds: tuple[str, ...] = (),
        seconds: float | Callable[[T], float] | None = None,
        last_good: float | None = None,
    ) -> T:
        """The answer kept for this key and audience, or the one `build` makes. `build` gives the answer and
        whether it may be kept. Callers who ask while it builds wait for it: it is built once. `kinds` are the
        kinds of change that drop it, and `seconds` how long it stands at most. `last_good` keeps a kept answer
        as the last good one for that many seconds (`last`). A build that raises keeps nothing."""
        full = (who, *key)
        with self._lock:
            entry = self._look(full)
            if entry is not None:
                return entry.value
            flight = self._flights.get(full)
            mine = flight is None
            if flight is None:
                flight = self._flights[full] = _Flight()
            stamp = self._stamp(tuple(sorted(kinds)))
        if not mine:
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            return flight.value
        try:
            value, keep = build()
            if keep:
                self._put(full, value, frozenset(kinds), seconds, stamp, (who, *key), last_good)
            flight.value = value
            return value
        except BaseException as err:
            flight.error = err
            raise
        finally:
            with self._lock:
                self._flights.pop(full, None)
            flight.done.set()

    async def answer_async(
        self,
        key: tuple,
        who: str,
        build: Callable[[], Awaitable[tuple[T, bool]]],
        kinds: tuple[str, ...] = (),
        seconds: float | Callable[[T], float] | None = None,
        last_good: float | None = None,
        renew: bool = False,
    ) -> T:
        """`answer` for a build that awaits. Callers share one build, as `answer`'s do. `renew` builds it again
        though an answer is kept, as a pass that reads ahead of the pages does; a build that raises, or that says
        not to keep its answer, leaves the kept one."""
        full = ("async", who, *key)
        with self._lock:
            entry = None if renew else self._look(full)
            if entry is not None:
                return entry.value
            flight = self._flights.get(full)
            mine = flight is None
            if flight is None:
                flight = self._flights[full] = _Flight(waiting=asyncio.get_running_loop().create_future())
            stamp = self._stamp(tuple(sorted(kinds)))
        if not mine:
            assert flight.waiting is not None
            value, error = await asyncio.shield(flight.waiting)
            if error is not None:
                raise error
            return value
        value, error = None, None
        try:
            value, keep = await build()
            if keep:
                self._put(full, value, frozenset(kinds), seconds, stamp, (who, *key), last_good)
            return value
        except BaseException as err:
            error = err
            raise
        finally:
            with self._lock:
                self._flights.pop(full, None)
            assert flight.waiting is not None
            if not flight.waiting.done():
                flight.waiting.set_result((value, error))

    def drop(self, *kinds: str) -> None:
        """Drop every answer that names one of these kinds of change, and any being built."""
        named = set(kinds)
        with self._lock:
            for kind in named:
                self._bumps[kind] = self._bumps.get(kind, 0) + 1
            for key in [k for k, entry in self._entries.items() if entry.kinds & named]:
                del self._entries[key]

    def clear(self) -> None:
        """Drop every answer, and any being built. The last good answers stay (`last`)."""
        with self._lock:
            self._clears += 1
            self._entries.clear()

    def last(self, key: tuple, who: str) -> Any | None:
        """The last good answer built for this key and audience, kept by `last_good`: what a caller serves in
        place of a build that failed. None when there is none, or it is older than `last_good` allowed."""
        full = (who, *key)
        with self._lock:
            found = self._last.get(full)
            if found is None:
                return None
            if time.monotonic() >= found[1]:
                del self._last[full]
                return None
            self._last.move_to_end(full)
            return found[0]

    def forget(self) -> None:
        """Drop every answer, and the last good ones too."""
        with self._lock:
            self._last.clear()
        self.clear()


_sets: weakref.WeakSet[Answers] = weakref.WeakSet()
_state_lock = threading.Lock()
# Where the stream was last read to, the time of the last read that worked, and whether the last one failed.
_position: int | None = None
_heard: float | None = None
_failing = False


def heard_recently() -> bool:
    """Whether the stream was read lately enough that no change can have been missed."""
    return _heard is not None and time.monotonic() - _heard < STALE_SECONDS


def drop(*kinds: str) -> None:
    """Drop what every set holds for these kinds of change."""
    for answers in list(_sets):
        answers.drop(*kinds)


def recorded(event_type: str) -> None:
    """Drop at once what every set holds for the kinds of change an event this process records names. The stream
    brings the event back seconds later (`follow`); until then, the read a page makes just after its own send would
    get the answer from before the change, and the page would hear of nothing more to read it again."""
    if kinds := CHANGES.get(event_type):
        drop(*kinds)


def forget_everything() -> None:
    """Drop every answer every set holds. The last good answers stay: they stand in only for a failed build."""
    for answers in list(_sets):
        answers.clear()


def reset() -> None:
    """Forget where the stream was read to, and drop everything, the last good answers too. For a test, which
    starts from nothing."""
    global _position, _heard, _failing
    with _state_lock:
        _position, _heard, _failing = None, None, False
    for answers in list(_sets):
        answers.forget()


def _kinds_of(types: list[str]) -> set[str]:
    return {kind for name in types for kind in CHANGES.get(name, ())}


def _follow(events: Any) -> None:
    """One turn of reading the stream, blocking: drop what each event of a kind changes."""
    global _position, _heard
    types = sorted(name for name, changes in CHANGES.items() if changes)
    if _position is None:
        # Nothing is kept from before this read, so it starts from the newest event.
        newest = events.read(limit=1, before_position=2**62).get("events") or []
        forget_everything()
        _position = max((e["position"] for e in newest), default=0)
        _heard = time.monotonic()
        return
    while True:
        found = (
            events.read(from_position=_position, limit=EVENTS_PER_READ, event_type=",".join(types)).get("events") or []
        )
        if found:
            drop(*_kinds_of([e.get("event_type") or "" for e in found]))
            _position = max(_position, *(e["position"] for e in found))
        _heard = time.monotonic()
        if len(found) < EVENTS_PER_READ:
            return


async def follow(events: Any) -> None:
    """One turn of the pass that hears the kinds of change from the event stream. When the stream cannot be read,
    an answer with no time limit that names an event's kind is not served (`_fresh`), a timed one stands until
    its limit, and the next turn starts again from the newest event, which drops everything kept before it."""
    global _position, _heard, _failing
    try:
        await asyncio.to_thread(_follow, events)
    except Exception as err:  # noqa: BLE001 - a stream that cannot be read must not leave older answers served
        _position, _heard = None, None
        if not _failing:
            log.warning(
                "could not read the event stream for what changed, so kept answers are built again: %s: %s",
                type(err).__name__,
                err,
                extra={"problem": "outside"},
            )
        _failing = True
        return
    _failing = False
