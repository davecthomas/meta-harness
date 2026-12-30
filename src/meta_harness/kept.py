# Created by the meta-harness in run t-d9ba4e7a94fb:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""An answer kept by what was asked and who may see it, built once when several ask together.

A route that is slow to build keeps its answer here instead of in a cache of its own. The answer is dropped by
the kinds of change it names (`CHANGES` in `events/types.py`), and a service hears those kinds from the event
stream through its follower (events/following.py), which calls `recorded` for each event. An event the service
records itself drops them at once (the event client calls `recorded` too), so the person who made the change reads
it on their next read. A kind covers many events, and most of them change nothing in a count of a few: such an answer
names the event types it is made from instead (`on`), and stands through every other. An answer with a time limit of its own
(`seconds`) is served until that limit, whether or not the stream was read: the limit says how old it may be.
An answer with no limit that names an event's kind is served only while the stream was heard in the last
STALE_SECONDS (`heard`), so it is never older than the store. The first the follower hears of the stream, at start
and after it could not be read (`lost`), drops everything kept before it, since a change may have been missed.

Who may see an answer is part of its key (`audience`): an answer kept for an admin is never served to a user,
one kept for a user is never served to another, and one kept for a person in one role is never served to them in
another. An error is never kept, and a build that raises tells every
caller that waited for it. A caller that asks for it (`last_good`) also keeps the last answer built as the last
good one, which drops and clears leave in place for that many seconds. The error still reaches the caller, which
may serve the last good answer in its place (`last`) when the failure is outside Muxxy, such as the code host's.
An answer that is slow to build is asked for with `at_once`: once a change drops it, the last one is served while the
next is built, so nobody waits for a build after the first.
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

from meta_harness import access_levels, errors, owners, passes
from meta_harness.events.types import CHANGES

log = logging.getLogger(__name__)

T = TypeVar("T")

# The most answers one set keeps; past it, the one asked for longest ago goes first.
KEPT_ANSWERS = 256
# An answer with no time limit that names an event's kind is served only while the stream was heard this recently.
STALE_SECONDS = 30.0
# The kinds an event can change. Any other name an answer gives is dropped by its owner alone.
EVENT_KINDS = frozenset(kind for kinds in CHANGES.values() for kind in kinds)
# What an event can drop: the answers that name one of its kinds, and those that name its type.
FROM_EVENTS = EVENT_KINDS | CHANGES.keys()
# How long `at_once` may serve the last answer built while it builds the next: past it, whoever asks waits.
LAST_SECONDS = 86_400.0


class NotHeard(errors.Fault):
    """An answer names an event type that no service hears, so no change would ever drop it."""


def _named(kinds: tuple[str, ...], on: tuple[str, ...]) -> tuple[str, ...]:
    """What drops an answer: the kinds of change and the event types it names.

    Raises:
        NotHeard: A type in `on` is not registered, or changes no kind, so the stream never brings it.
    """
    if missing := sorted(name for name in on if not CHANGES.get(name)):
        raise NotHeard(f"No service hears {', '.join(missing)}, so an answer kept until it comes would never change.")
    return tuple(sorted({*kinds, *on}))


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
        # The build under way behind each last answer (`at_once`), so many who ask start one.
        self._behind: dict[tuple, asyncio.Task[Any]] = {}
        self._clears = 0
        self._bumps: dict[str, int] = {}
        self._lock = threading.Lock()
        _sets.add(self)

    def _fresh(self, entry: _Entry) -> bool:
        """Whether a kept answer may be served: until its own time limit, or, with none, while no change it names
        can have been missed."""
        if entry.expires is not None:
            return time.monotonic() < entry.expires
        return not (entry.kinds & FROM_EVENTS) or heard_recently()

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
        on: tuple[str, ...] = (),
    ) -> T:
        """The answer kept for this key and audience, or the one `build` makes. `build` gives the answer and
        whether it may be kept. Callers who ask while it builds wait for it: it is built once. `kinds` are the
        kinds of change that drop it, `on` the event types that do, and `seconds` how long it stands at most.
        `last_good` keeps a kept answer as the last good one for that many seconds (`last`). A build that raises
        keeps nothing."""
        kinds = _named(kinds, on)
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
        on: tuple[str, ...] = (),
    ) -> T:
        """`answer` for a build that awaits. Callers share one build, as `answer`'s do. `renew` builds it again
        though an answer is kept, as a pass that reads ahead of the pages does; a build that raises, or that says
        not to keep its answer, leaves the kept one."""
        kinds = _named(kinds, on)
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

    async def at_once(
        self,
        name: str,
        key: tuple,
        who: str,
        build: Callable[[], Awaitable[tuple[T, bool]]],
        kinds: tuple[str, ...] = (),
        seconds: float | Callable[[T], float] | None = None,
        on: tuple[str, ...] = (),
    ) -> tuple[T, bool]:
        """The answer, and whether a newer one is being built. The kept answer comes with False. Once a change or its
        own limit drops it, the last one built comes with True, and the next is built behind it, as the work called
        `name`. The caller says so in what it serves (`renewing`), and the console reads it again a moment later
        (data.ts). With no last answer, the caller waits for the build, as in `answer_async`.

        A build behind it that fails takes the last answer with it. So the next who asks waits for a build and is told
        why it fails, and no page shows an old answer as if it were the newest.

        The last answer was built from what `who` could read then. Someone who can lose the right to read part of it
        asks with `answer_async`, which never serves what a change dropped."""

        def built() -> Awaitable[T]:
            return self.answer_async(key, who, build, kinds, seconds, last_good=LAST_SECONDS, on=on)

        async def behind() -> None:
            try:
                await built()
            except BaseException:
                with self._lock:
                    self._last.pop((who, *key), None)
                raise

        with self._lock:
            kept_now = self._look(("async", who, *key))
        last = self.last(key, who) if kept_now is None else None
        if kept_now is not None or last is None:
            return await built(), False
        under_way = self._behind.get((who, *key))
        if under_way is None or under_way.done():
            self._behind = {of: task for of, task in self._behind.items() if not task.done()}
            self._behind[(who, *key)] = passes.once(name, behind(), everywhere=True)
        return last, True

    def drop(self, *kinds: str) -> None:
        """Drop every answer that names one of these kinds of change or event types, and any being built."""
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
# When the stream was last heard, None from the start or a loss until it is, and whether it was last lost.
_heard: float | None = None
_failing = False


def heard_recently() -> bool:
    """Whether the stream was heard lately enough that no change can have been missed."""
    return _heard is not None and time.monotonic() - _heard < STALE_SECONDS


def drop(*kinds: str) -> None:
    """Drop what every set holds for these kinds of change."""
    for answers in list(_sets):
        answers.drop(*kinds)


def recorded(event_type: str) -> None:
    """Drop at once what every set holds for an event's type and the kinds of change it names: one the stream brought,
    or one this process records. The stream brings that one back a moment later; until then, the read a page makes just after its
    own send would get the answer from before the change, and the page would hear of nothing more to read it again."""
    if kinds := CHANGES.get(event_type):
        drop(event_type, *kinds)


def forget_everything() -> None:
    """Drop every answer every set holds. The last good answers stay: they stand in only for a failed build."""
    for answers in list(_sets):
        answers.clear()


def reset() -> None:
    """Forget that the stream was heard, and drop everything, the last good answers too. For a test, which starts
    from nothing."""
    global _heard, _failing
    with _state_lock:
        _heard, _failing = None, False
    for answers in list(_sets):
        answers.forget()


def heard() -> None:
    """The stream was heard just now: an event of it, or the event service's keepalive. The first time after a start or
    a loss drops everything kept before it, since a change may have been missed."""
    global _heard, _failing
    if _heard is None:
        forget_everything()
    with _state_lock:
        _heard, _failing = time.monotonic(), False


def unheard() -> None:
    """What the stream said since it was last heard is not known. Until it is heard again, an answer with no time
    limit that names an event's kind is not served (`_fresh`), and a timed one stands until its limit."""
    global _heard
    with _state_lock:
        _heard = None


def lost(err: Exception) -> None:
    """The stream could not be read, so what is kept may be older than the store (`unheard`). Logged once, until it
    is heard again."""
    global _failing
    unheard()
    if not _failing:
        log.warning(
            "could not read the event stream for what changed, so kept answers are built again: %s: %s",
            type(err).__name__,
            err,
            extra={"problem": "outside"},
        )
    with _state_lock:
        _failing = True
