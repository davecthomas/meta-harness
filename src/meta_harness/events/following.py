"""What a service hears of the event log as it is written (docs/technical-design.md, "Event service").

An event says when to look, never what to do: a page, a kept answer or a pass reads the current records again, so a
lost, late or repeated event does no harm. `Follower` reads the event service's live stream and hands each event to
what wants it in this service: the answers it keeps (kept.py) and the passes that named the event's type
(passes.on, passes.every). A reader that makes a record of each event, such as System health, reads the log itself and
keeps its place.

A service starts its follower, and the check that an event it records comes back to it, with `start`. Both run in
every copy of the service, since each copy keeps answers of its own. A pass with no timer starts after them, since
only the follower wakes it. While the stream cannot be read, kept answers that an event would drop are not served, and
passes with a timer go on by it. A new connection reads what came meanwhile, so the other passes are woken for it then.
Before the first connection there is no place to read on from, so each of them looks at everything once it opens.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from meta_harness import errors, kept, passes
from meta_harness.events import types
from meta_harness.events.client import Events
from meta_harness.health import scheduled

log = logging.getLogger("meta_harness.events.following")

# How long the stream may send nothing, its keepalive every 5 seconds included, before the connection counts as lost.
# Shorter than LOST_SECONDS, so a connection that goes silent is tried again before anything reports it.
QUIET_SECONDS = 15.0
# How long after a connection ends the next is made, and how long once the stream counts as lost.
AGAIN_SECONDS = 1.0
FAILING_SECONDS = 15.0
# How long the stream may go unheard while it is tried again, before anything reports it: the event service restarts at
# every deploy, and answers again in a few seconds.
LOST_SECONDS = 30.0
# How far behind the newest position it heard a new connection starts: an event may commit after a later one, and the
# event service looks as far behind for it (service.REREAD_WINDOW).
BACK = 1_000
# How many events it knows again: all that a new connection may send twice.
REMEMBERED = 2 * BACK
# How often a service checks that an event it records comes back, and how long it waits for one.
CHECK_SECONDS = 60.0
CHECK_WAIT_SECONDS = 30.0
CHECK_NAME = "events check"
PING = "debug_ping"


class Stream(Protocol):
    """The event service's live stream: `EventClient.live`, or a test's own."""

    def live(self, from_position: int, types: Collection[str], quiet: float) -> AsyncGenerator[str, None]: ...


@dataclass(frozen=True)
class Check:
    """One check that an event this service records comes back: when it was sent, and the seconds it took, or None
    when it did not come back."""

    at: datetime
    seconds: float | None


# What the last check found, in this process.
_checked: Check | None = None


def last_check() -> Check | None:
    """What this service's last check of its events found. None before the first ends."""
    return _checked


class Follower:
    """Hears the event log for one service. `turn` is one connection, which a pass repeats, and `hear` is the one way
    in for an event."""

    def __init__(self, service: str, stream: Stream) -> None:
        # What a person calls the service, for a log line.
        self.service = service
        self.stream = stream
        # The position it started from, and the newest it heard. None until the stream has said one.
        self._first: int | None = None
        self._newest = 0
        # The ids of the events it handed out, the oldest first.
        self._handed: dict[str, None] = {}
        # When it last heard the stream, on the monotonic clock: its first turn until it has heard any.
        self._heard: float | None = None
        self._failing = False
        self._open = asyncio.Event()
        # The events its checks wait for, by id.
        self._sent: dict[str, asyncio.Event] = {}
        self._checks = 0

    def types(self) -> frozenset[str]:
        """The event types something in this service wants now: those that change what a kept answer holds, those a
        pass named, and the check's own."""
        return frozenset(types.naming()) | passes.woken_by() | {PING}

    def pace(self) -> float:
        """How many seconds the next connection waits: longer once the stream counts as lost, so an outage is not
        logged every second."""
        return FAILING_SECONDS if self._failing else AGAIN_SECONDS

    async def turn(self) -> None:
        """One connection to the stream, from the newest event the first time. After it is lost, the next goes on from
        BACK positions before the newest heard, never before where the first started. It ends without a failure when a
        pass that started since names another type, and the next asks for that too. It also ends without one when the
        stream was heard less than LOST_SECONDS ago: the next connection usually works.

        Raises:
            errors.OutsideError: The stream was lost, and has not been heard for LOST_SECONDS.
        """
        asked = self.types()
        if self._heard is None:
            self._heard = time.monotonic()
        if self._first is None:
            kept.unheard()
        start = -1 if self._first is None else max(self._first, self._newest - BACK)
        try:
            async with contextlib.aclosing(self.stream.live(start, asked, QUIET_SECONDS)) as lines:
                async for line in lines:
                    self._read(line)
                    if self.types() - asked:
                        return
        except Exception as err:
            # An error that is not another system's is Muxxy's own, and a next try would hide it.
            if isinstance(err, errors.OutsideError) and time.monotonic() - self._heard < LOST_SECONDS:
                kept.unheard()
                log.warning(
                    "the %s lost its connection to the event stream (%s: %s); trying again in %.0f second",
                    self.service,
                    type(err).__name__,
                    err,
                    AGAIN_SECONDS,
                    extra={"problem": "outside"},
                )
                return
            self._failing = True
            kept.lost(err)
            raise

    def _read(self, line: str) -> None:
        """One line of the stream. Any line, the keepalive included, says the log is heard."""
        kept.heard()
        self._heard, self._failing = time.monotonic(), False
        self._open.set()
        if line.startswith("id: "):
            position = int(line.removeprefix("id: "))
            if self._first is None:
                self._first = position
                passes.log_heard()
            self._newest = max(self._newest, position)
        elif line.startswith("data: "):
            self.hear(json.loads(line.removeprefix("data: ")))

    def hear(self, event: dict[str, Any]) -> None:
        """Hands one event to what wants it in this service, once however often it comes: kept answers its type
        changes are dropped, and the passes that named its type are woken."""
        event_id = str(event["event_id"])
        if event_id in self._handed:
            return
        self._handed[event_id] = None
        while len(self._handed) > REMEMBERED:
            del self._handed[next(iter(self._handed))]
        kept.recorded(event["event_type"])
        passes.hear(event)
        if (back := self._sent.get(event_id)) is not None:
            back.set()

    async def check(self, events: Events, result: scheduled.Result | None = None) -> None:
        """Records one event through the service's own client and waits for it to come back on the stream, so a break
        anywhere between the two is a problem System health lists. Keeps what it found (`last_check`)."""
        global _checked
        # An event recorded before the first connection opens is not sent on it.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._open.wait(), CHECK_WAIT_SECONDS)
        self._checks += 1
        event_id, at, sent = str(uuid.uuid4()), datetime.now(UTC), time.monotonic()
        back = self._sent[event_id] = asyncio.Event()
        try:
            events.emit(PING, {"n": self._checks, "note": f"events check: {self.service}"}, event_id=event_id)
            await asyncio.wait_for(back.wait(), CHECK_WAIT_SECONDS)
        except TimeoutError:
            _checked = Check(at, None)
            if result is not None:
                result.passed = False
            log.error(
                "an event the %s sent did not come back in %.0f seconds, so the %s may act late on what changes. To "
                "fix: check that the event service runs, and read its log",
                self.service,
                CHECK_WAIT_SECONDS,
                self.service,
                extra={"problem": "outside"},
            )
        else:
            _checked = Check(at, time.monotonic() - sent)
        finally:
            del self._sent[event_id]


def start(service: str, events: Events, stream: Stream) -> list[asyncio.Task[Any]]:
    """Starts what follows the log for a service, in each of its copies: the follower and the check that an event
    comes back. Returns their tasks, which the service ends as it stops. events: the service's own client, which
    records the check's event."""
    follower = Follower(service, stream)
    # The first turn may wait for the stream to open as well as for the ping to come back.
    probe = scheduled.Check(service, CHECK_NAME, CHECK_SECONDS, 2 * CHECK_WAIT_SECONDS)

    async def check() -> None:
        async with probe.observe() as result:
            await follower.check(events, result)

    return [
        passes.every(
            passes.FOLLOWING,
            follower.pace,
            follower.turn,
            everywhere=True,
            why="It is what hears the events.",
        ),
        passes.every(
            CHECK_NAME,
            probe.seconds,
            check,
            everywhere=True,
            why="It is what checks that an event arrives.",
        ),
    ]
