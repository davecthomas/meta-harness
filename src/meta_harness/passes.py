"""Every piece of background work a service starts (AGENTS.md).

A service starts a pass that repeats with `on`: it runs as the service starts, and then only when an event says that
something changed, or when something it waits for falls due. A pass on a timer (`every`) is the exception. It says
which events wake it before its time (`on`), or `why` no event can, and tests/test_passes.py lists each one. A piece of
work behind a request starts with `once`. Work whose answer the caller waits for, beside other work or under a time
limit, starts with `awaited`. Reads that need nothing of each other run side by side in `together`, which stops the
rest when one fails. A part of a turn that must not stop the parts after it runs in `part`. Each runs under this
module's care: it is named, its failure is caught, logged as that pass's own problem and kept, and
`status` says when it last ran and why it last failed, so the page that shows its results can say so. A pass that
fails every time used to look the same as one with nothing to do, and a task started behind a request and never
awaited lost its failure altogether.

A repeating pass is the deployment's own work (`Work.for_deployment`), and its body names the goal it works for,
turn by turn. Work behind a request keeps the request's `Work`.

Work that runs by the clock, once an hour or once a day, asks `due` or runs in `when_due`. The time it last started
is kept in the database, so a restart runs nothing before its time: every deploy restarts the services, and work
timed in memory ran again on each one.

A deploy starts a service's new copy beside the old one, and the old one stops once the new one serves
(deploy/vm/services.sh, swap_slot). Both serve requests for those seconds, but a service's own work, whose effects
are shared, runs in one copy at a time: the one that leads (`lead`). A service that does such work bids to lead when
it starts. Its `on`, `every` and `once` work waits until it leads, and so does other work that must not run twice,
through `leading` (the planner's goal lock and its requests that change something). Work that keeps this copy's own state,
such as a cache or a claim this copy holds, runs in every copy (`everywhere`). A copy lets its lead go only once all
it started has ended (`resign`), and the next copy takes over what it left before it changes anything. A process
that never bid, such as a test's or a command's, leads at once.

An event only says when to look. A pass that names event types reads the current records at each turn and decides
from them, so a late or repeated event does no harm. The service's follower (events/following.py) hands each event to
`hear`, and hears again what came while its connection was lost. The timer of a pass that has one still runs it, on a
clock no event moves. A pass with none makes up for what it missed by looking at everything again: after a turn or a
part of one failed, when its copy takes the lead, and once the follower hears the log for the first time. No pass
writes a retry of its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import itertools
import logging
import math
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Coroutine
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any, TypeVar, overload

from meta_harness import db, display, errors, retrying, said
from meta_harness.events import problem
from meta_harness.events.types import CHANGES, OWN
from meta_harness.work import Work

A = TypeVar("A")
B = TypeVar("B")
C = TypeVar("C")
T = TypeVar("T")

# How long a pass that died is left before it is started again.
RESTART_SECONDS = 30.0
# The least time from the start of one woken turn of a pass to the start of its next, or of one of its lines to the
# start of that line's next (`_Wakes`). A turn may read a tracker and the code host, and this holds a busy pass, or
# a busy goal of a pass whose goals have a turn each, to six such turns per minute.
WOKEN_APART_SECONDS = 10.0
# How many lines of a pass may have a woken turn at once (`every`, per_goal). Each turn reads the database, and may
# read a tracker and the code host: a burst of changes to many goals has its turns a few at a time.
WOKEN_AT_ONCE = 4
# How many woken turns in a row a pass may cause itself for one item. Its next wake of itself for that item waits for
# the timer: a turn that changes nothing records nothing, so only a defect gets this far.
SELF_WAKES = 5
# The name of the pass that hears the event log in a service (events/following.py).
FOLLOWING = "following events"
# How long a pass with no timer (`on`) waits after a turn that failed before it looks at everything again, and how long
# events of an item it kept waking itself for stay unheard (SELF_WAKES). Each wait doubles while that goes on, up to the
# longest.
AGAIN_FIRST = timedelta(seconds=30)
AGAIN_LONGEST = timedelta(minutes=15)
# How many of the events a pass recorded are remembered, to know them when they come back.
OWN_EVENTS = 2_000
# How often a copy that does not lead asks again, and how often the leader checks the connection that holds its lead.
LEAD_ASK_SECONDS = 1.0
LEAD_CHECK_SECONDS = 5.0
# How often a copy that resigns looks whether its requests that change something have ended.
CHANGES_ASK_SECONDS = 0.05


@dataclass
class Status:
    """What is known of one pass in this process."""

    name: str
    runs: int = 0
    failures: int = 0
    # How many runs have failed since the last that worked.
    failing: int = 0
    last_started: float | None = None
    last_ended: float | None = None
    # The text of the last failure, as a person may read it; empty once a run works.
    last_error: str = ""
    seconds: float = 0.0
    # How many turns the timer started, and how many an event did. For a pass with no timer (`on`), by_timer counts its
    # looks at everything: as it starts, when something falls due and to make up for what it missed.
    by_timer: int = 0
    by_event: int = 0
    # The event types that wake the pass, or why no event can. Neither for a part of a turn or work behind a request.
    on: tuple[str, ...] = ()
    why: str = ""

    def shown(self) -> dict[str, Any]:
        """As a page reads it."""
        return {
            "name": self.name,
            "runs": self.runs,
            "failures": self.failures,
            "failing": self.failing,
            "last_started": self.last_started,
            "last_ended": self.last_ended,
            "last_error": self.last_error,
            "seconds": round(self.seconds, 3),
            "by_timer": self.by_timer,
            "by_event": self.by_event,
            "on": list(self.on),
            "why": self.why,
        }


_statuses: dict[str, Status] = {}
# Tasks this module started, held so none is collected while it runs.
_running: set[asyncio.Task[Any]] = set()
# What `settled` waits for: the work `once` started, and each pass's wake until the turn that answers it ends. Each is
# numbered in the order it started (`mark`), and named. A test's clients run their apps on threads of their own, so
# the numbers come from one counter that never hands out one number twice.
_behind: dict[asyncio.Future[Any], tuple[int, str]] = {}
_numbers = itertools.count(1)
_started = 0
# How long `settled` waits before it says what is still running.
SETTLE_SECONDS = 20.0


@dataclass
class _Run:
    status: Status
    started: float = field(default_factory=time.monotonic)

    def __post_init__(self) -> None:
        self.status.runs += 1
        self.status.last_started = time.time()

    def ended(self, err: BaseException | None, logged: bool = True) -> None:
        self.status.seconds = time.monotonic() - self.started
        self.status.last_ended = time.time()
        if err is None:
            self.status.failing, self.status.last_error = 0, ""
            return
        self.status.failures += 1
        self.status.failing += 1
        self.status.last_error = said.capped(str(err)) or "It failed and gave no reason."
        if not logged:
            return
        # Each pass logs under its own name, so Muxxy Health holds each pass's failures as one problem.
        logging.getLogger(f"meta_harness.passes.{self.status.name}").error(
            "the %s pass failed (%d in a row): %s: %s",
            self.status.name,
            self.status.failing,
            type(err).__name__,
            err,
            exc_info=err,
        )


def status(name: str) -> Status:
    """What is known of a pass: when it last ran, how it went, and why it last failed."""
    return _statuses.setdefault(name, Status(name))


def statuses() -> list[dict[str, Any]]:
    """Every pass this process has started, as a page reads them."""
    return [s.shown() for s in sorted(_statuses.values(), key=lambda s: s.name)]


async def run(name: str, body: Callable[[], Awaitable[Any]]) -> Any:
    """Runs one turn of a pass now and returns what its body returns. A failure is recorded, logged and raised.

    Raises:
        Exception: Whatever the body raised.
    """
    with problem.operation():
        turn = _Run(status(name))
        try:
            result = await body()
        except asyncio.CancelledError:
            raise
        except BaseException as err:
            turn.ended(err)
            raise
        turn.ended(None)
        return result


async def part(name: str, body: Callable[[], Awaitable[Any]]) -> Any:
    """Runs one part of a larger turn, whose failure must not stop the parts after it: the failure is recorded
    and logged under the part's own name, and None is returned. The turn of a pass with no timer counts as failed
    then, so the pass comes back to what the part left undone (`on`)."""
    try:
        return await run(name, body)
    except Exception:  # noqa: BLE001 - recorded and logged by run; the turn goes on
        _part_failed()
        return None


def left_undone() -> None:
    """Says that the running turn leaves something undone that no event will say can be done now, such as a message it
    could not send. The turn goes on, and the pass comes back to it as it does after a failed part (`on`)."""
    _part_failed()


def _part_failed() -> None:
    """Tells the running turn of a pass, when there is one, that something in it failed."""
    if (turn := _turning.get()) is not None:
        turn.failed = True
        if turn.over:
            # Work the turn left behind (`once`) failed after the turn had ended.
            turn.wakes.again()


log = logging.getLogger(__name__)


@dataclass
class _Lead:
    """This process's bid to lead its service (`lead`)."""

    service: str
    # What a copy that stopped left, done once, before this one changes anything.
    takeover: Callable[[], Awaitable[Any]] | None
    # Set while this process leads. Cleared for good once it resigns, so nothing waiting for the lead starts then.
    now: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[Any] | None = None
    # The connection that holds the lock while this process leads.
    conn: Any = None
    took_over: bool = False
    # How many times it has taken the lead: a pass's first turn of each lead is the timer's (`_Wakes`).
    taken: int = 0


# This process's bid: None in a process that never bid, which leads at once (`leading`).
_lead: _Lead | None = None


async def leading() -> None:
    """Waits until this process leads its service: at once in one that never bid (`lead`). In one that has resigned,
    for ever: it is stopping, and the next copy does the work."""
    if _lead is not None:
        await _lead.now.wait()


def leads() -> bool:
    """Whether this process leads its service now."""
    return _lead is None or _lead.now.is_set()


# The advisory locks of leads: a pair of keys, so none can be the single key `mh migrate` locks (migrations.py).
# Neither the pair nor `take_lead`'s key for a service ever changes: two releases with different keys would both
# lead while a deploy runs them side by side.
LEADS = 7_200_002


def take_lead(conn: Any, service: str) -> bool:
    """Takes SERVICE's lead on CONN when no other connection holds it: true when it did. Postgres holds it until the
    connection ends or forgets its locks (db.FORGET)."""
    return bool(conn.execute("SELECT pg_try_advisory_lock(%s, hashtext(%s))", (LEADS, service)).fetchone()[0])


def _holds(conn: Any) -> bool:
    try:
        conn.execute("SELECT 1")
    except Exception:  # noqa: BLE001 - a connection that answers nothing holds no lock
        return False
    return True


class SecondLead(errors.Fault):
    """A process bid to lead twice: each process runs one service, which bids once."""


def lead(service: str, takeover: Callable[[], Awaitable[Any]] | None = None) -> None:
    """Bids to lead SERVICE, and leads it once no other copy does, until the service stops (`resign`). The lead is a
    Postgres advisory lock on a connection of the process's own, which Postgres lets go when the connection ends,
    however the process ends. A copy that stops gives it up once nothing it started still runs (`resign`), and the
    next copy takes it within LEAD_ASK_SECONDS. TAKEOVER, the service's work on what a copy that stopped left, runs
    once the lock is taken and before this copy leads, so nothing this copy does meets it half done. A connection
    that stops answering loses the lead, and the bid starts again."""
    global _lead
    if _lead is not None:
        raise SecondLead(f"this process already bids to lead the {_lead.service}, and asked to lead the {service}")
    bid = _Lead(service, takeover)
    _lead = bid
    bid.task = _keep(asyncio.create_task(_bids(bid), name=f"lead of the {service}"))


async def _bids(bid: _Lead) -> None:
    while True:
        try:
            await _hold(bid)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 - the bid starts again: a copy that never leads does no own work
            log.warning(
                "the %s could not hold its lead: %s: %s. It bids again", bid.service, type(err).__name__, err,
                extra={"problem": "outside"},
            )  # fmt: skip
        else:
            log.warning(
                "the %s lost its lead: its connection to the database ended. It bids again", bid.service,
                extra={"problem": "outside"},
            )  # fmt: skip
        await asyncio.sleep(LEAD_CHECK_SECONDS)


async def _hold(bid: _Lead) -> None:
    """One bid: takes the lead once it is free, takes over, and keeps the lead while its connection answers. Cancelled
    as the service stops, it keeps the connection: `resign` lets the lead go once this process's work has ended."""
    bid.conn = await asyncio.to_thread(
        db.session, Work.for_deployment(f"the lead of the {bid.service}"), autocommit=True
    )
    try:
        while not await asyncio.to_thread(take_lead, bid.conn, bid.service):
            await asyncio.sleep(LEAD_ASK_SECONDS)
        if bid.takeover is not None and not bid.took_over:
            await bid.takeover()
            bid.took_over = True
        _take_up(bid)
        log.info("this %s leads: it does the %s's own work", bid.service, bid.service)
        while await asyncio.to_thread(_holds, bid.conn):
            await asyncio.sleep(LEAD_CHECK_SECONDS)
    except asyncio.CancelledError:
        raise
    except BaseException:
        await _let_go(bid)
        raise
    await _let_go(bid)


def _take_up(bid: _Lead) -> None:
    """This process leads from now on. Its waiting passes are stirred: a pass with no timer heard nothing while this
    copy did not lead, so it looks at everything now."""
    bid.taken += 1
    bid.now.set()
    for wakes in list(_waking):
        wakes.stir()


async def _let_go(bid: _Lead) -> None:
    """Gives the lead's connection back, which forgets its advisory locks (db.FORGET) and so lets the lead go."""
    bid.now.clear()
    conn, bid.conn = bid.conn, None
    if conn is not None:
        await asyncio.to_thread(conn.close)


# Requests that may change something, running now in this process (`changing`).
_changing = 0


@contextlib.asynccontextmanager
async def changing() -> AsyncIterator[None]:
    """Counts a request that may change something while it runs, so `resign` lets the lead go only once none runs:
    a request's thread runs on after its stop cuts it short."""
    global _changing
    _changing += 1
    try:
        yield
    finally:
        _changing -= 1


async def resign() -> None:
    """Lets this process's lead go as its service stops, once nothing it started still runs: every pass and piece of
    work it started is ended, and every thread they left running has returned. Only then can the next copy lead,
    so none of this copy's work ever runs beside the next copy's. The service calls it last as it stops. A process
    that never bid has nothing to let go."""
    global _lead
    bid = _lead
    if bid is None:
        return
    bid.now.clear()
    # Requests already changing something end first: their work may start more, which ends below.
    while _changing > 0:
        await asyncio.sleep(CHANGES_ASK_SECONDS)
    loop = asyncio.get_running_loop()
    work = [task for task in list(_running) if task is not asyncio.current_task() and task.get_loop() is loop]
    for task in work:
        task.cancel()
    await asyncio.gather(*work, return_exceptions=True)
    # A task cancelled while it waited on a thread left that thread running. Nothing runs in threads after this.
    await loop.shutdown_default_executor()
    if bid.conn is not None:
        bid.conn.close()
    _lead = None


def _keep(task: asyncio.Task[Any]) -> asyncio.Task[Any]:
    _running.add(task)
    task.add_done_callback(_running.discard)
    return task


def once(name: str, work: Coroutine[Any, Any, Any], everywhere: bool = False) -> asyncio.Task[Any]:
    """Starts a piece of work behind a request, or at startup, and returns its task. It keeps the `Work` in effect
    where it is started. A failure is recorded and logged under the pass's name, never lost, and the task ends
    without raising. It runs once this process leads its service (`lead`), unless it keeps this copy's own state
    (everywhere)."""

    async def body() -> Any:
        if not everywhere:
            await leading()
        return await work

    task = _keep(asyncio.create_task(part(name, body), name=name))
    _wait_for(task, name)
    # Work cancelled before it began, such as work waiting for a lead its service stopped before it took, never ran.
    task.add_done_callback(lambda done: work.close() if done.cancelled() else None)
    return task


def _wait_for(work: asyncio.Future[Any], name: str) -> None:
    """Numbers a piece of work, or a wake, for `settled` to wait for until it ends. One numbered before takes a new
    number, so a wake that a second event joins is waited for by who sent that event."""
    global _started
    if work not in _behind:
        work.add_done_callback(lambda done: _behind.pop(done, None))
    _started = number = next(_numbers)
    _behind[work] = number, name


def mark() -> int:
    """How much work `once` and the events have started so far: what `settled` waits for is what started after a
    mark."""
    return _started


async def settled(seconds: float = SETTLE_SECONDS, since: int = 0) -> None:
    """Waits until the work `once` started on this event loop after the mark `since` has ended, work it started in
    turn included, so a caller reads the state a request promised and not one half written. A pass an event woke
    since the mark (`hear`) is waited for too, until the turn that answers the event has ended, and so is a timer's
    turn that started since the mark beside the events' turns (`every`). Work started before the
    mark, such as a listener a service starts for its whole life, is not waited for. The tests' clients wait for it
    after each request (tests/settling.py): a request that answered before its work behind it was done made a
    test's next read pass or fail by timing.

    Raises:
        TimeoutError: Work was still running after SECONDS; the message names it.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    me = asyncio.current_task()

    def pending() -> dict[asyncio.Future[Any], str]:
        return {
            work: name
            for work, (at, name) in list(_behind.items())
            if at > since and not work.done() and work is not me and work.get_loop() is loop
        }

    while waiting := pending():
        left = deadline - loop.time()
        if left <= 0:
            names = ", ".join(sorted(set(waiting.values())))
            raise TimeoutError(f"work behind a request was still running after {display.duration(seconds)}: {names}")
        await asyncio.wait(waiting, timeout=left)


def awaited(name: str, work: Coroutine[Any, Any, Any], everywhere: bool = False) -> asyncio.Task[Any]:
    """Starts work whose answer the caller waits for, beside other work or under a time limit, and returns its
    task. It keeps the `Work` in effect where it is started. A failure is recorded under the name and raised to
    whoever awaits the task, which reports it: it is logged there, once. It runs once this process leads its service
    (`lead`), unless it changes nothing another copy shares (everywhere), such as a search or a conversation."""

    async def body() -> Any:
        if not everywhere:
            await leading()
        turn = _Run(status(name))
        try:
            result = await work
        except asyncio.CancelledError:
            raise
        except BaseException as err:
            turn.ended(err, logged=False)
            raise
        turn.ended(None)
        return result

    task = _keep(asyncio.create_task(body(), name=name))
    task.add_done_callback(lambda done: work.close() if done.cancelled() else None)
    return task


@dataclass(frozen=True)
class On:
    """An event type that wakes a pass only for the events of it that say something the pass acts on, such as a goal's
    change that changed its status. A pass names one in its `on` in place of the type alone. when: whether an event of
    the type wakes the pass. It gets the event as its recorder sends it or as the tail gives it, so it reads the
    payload."""

    event_type: str
    when: Callable[[dict[str, Any]], bool]


Item = tuple[str, str]


def _one(value: object) -> frozenset[str]:
    return frozenset({str(value)}) if value else frozenset()


def _people(event: dict[str, Any]) -> frozenset[str]:
    """The emails an event names, in lower case: whoever did it, when it changed something of their own (types.OWN),
    and whoever its payload says it is about, such as the person whose role changed."""
    theirs = set(CHANGES.get(str(event.get("event_type") or ""), ())) & set(OWN)
    named = (event.get("actor") if theirs else "", (event.get("payload") or {}).get("email"))
    return frozenset(str(each).strip().lower() for each in named if each)


@dataclass(frozen=True)
class Woken:
    """Why a pass's turn runs, which the turn of a pass that names event types (`on`) takes. `everything` on the
    timer's turn, and for an event that names nothing. The goals, tasks, issues (their refs), repos and people (their
    emails) are those the waking events named: where to look, or, on a turn that looks at everything, what changed just
    now. What to do there is read from the current records."""

    everything: bool = False
    goals: frozenset[str] = frozenset()
    tasks: frozenset[str] = frozenset()
    issues: frozenset[str] = frozenset()
    repos: frozenset[str] = frozenset()
    people: frozenset[str] = frozenset()
    # The types of the events that woke it. None on the timer's turn, though `several` keeps those of a wake it answers.
    types: frozenset[str] = frozenset()
    # The fields that changed, for an event that says so, such as `status` for a goal's.
    fields: frozenset[str] = frozenset()
    # What each event named by itself, when it holds several (`apart`).
    several: frozenset[Woken] = field(default=frozenset(), compare=False, repr=False)

    @classmethod
    def by(cls, event: dict[str, Any]) -> Woken:
        """What one event names, as the event service's tail gives it. One that names no goal, task, issue, repo or
        person means everything. So does one that names a task and has no `goal_id` key: an event service from before the
        tail gave it answered, and which goal the task is in is not known."""
        payload = event.get("payload") or {}
        types = frozenset({str(event.get("event_type") or "")})
        if event.get("task_id") and "goal_id" not in event:
            return cls(everything=True, types=types)
        found = cls(
            goals=_one(event.get("goal_id")),
            tasks=_one(event.get("task_id")),
            issues=_one(payload.get("ref")),
            repos=_one(payload.get("repo")),
            people=_people(event),
            types=types,
            fields=frozenset(payload.get("changes") or {}) if isinstance(payload.get("changes"), dict) else frozenset(),
        )
        return found if found.items else replace(found, everything=True)

    @classmethod
    def sent(cls, event: dict[str, Any]) -> Woken:
        """What an event names as its recorder sends it, before the tail works out its goal: the goal is in its tags or
        its payload, where the tail looks first. One that names nothing means everything."""
        payload, tags = event.get("payload") or {}, event.get("tags") or {}
        found = cls(
            goals=_one(tags.get("goal_id") or payload.get("goal_id")),
            tasks=_one(event.get("task_id")),
            issues=_one(payload.get("ref")),
            repos=_one(payload.get("repo")),
            people=_people(event),
        )
        return found if found.items else replace(found, everything=True)

    @property
    def by_timer(self) -> bool:
        """Whether the timer started the turn. An event that names nothing means everything too, and is an event."""
        return self.everything and not self.types

    @classmethod
    def on_time(cls, answers: Woken | None) -> Woken:
        """The timer's turn: everything, with what the events named that wait for it (answers). The turn answers them, so
        whatever a pass keeps in memory of what they name is as old for it as for a turn of their own."""
        if answers is None:
            return cls(everything=True)
        return replace(answers, everything=True, types=frozenset(), several=answers.apart)

    @property
    def items(self) -> frozenset[Item]:
        """Each thing it names, with its kind; for `everything`, that alone."""
        if self.everything:
            return frozenset({("everything", "")})
        kinds = {
            "goal": self.goals,
            "task": self.tasks,
            "issue": self.issues,
            "repo": self.repos,
            "person": self.people,
        }
        return frozenset((kind, name) for kind, names in kinds.items() for name in names)

    @property
    def apart(self) -> frozenset[Woken]:
        """What each of its events named, by itself: a pass that acts on what an event of one type names must not take
        it from an event of another."""
        return self.several or frozenset({self})

    def __or__(self, other: Woken) -> Woken:
        """What the two name together."""
        return Woken(
            self.everything or other.everything,
            self.goals | other.goals,
            self.tasks | other.tasks,
            self.issues | other.issues,
            self.repos | other.repos,
            self.people | other.people,
            self.types | other.types,
            self.fields | other.fields,
            self.apart | other.apart,
        )


class WakesNotSaid(errors.Fault):
    """A repeating pass was started with neither the events that wake it nor why no event can, or with both."""


class NotFollowed(errors.Fault):
    """A pass that only events wake was started in a process that hears none."""


@dataclass
class _Wake:
    """The events that have woken a pass and wait for its next turn."""

    woken: Woken
    # What an event the pass did not record itself named.
    others: frozenset[Item]
    # Done once the turn that answers it has ended, for `settled`.
    answered: asyncio.Future[None]
    # The woken turns that recorded one of its events and still run. Its own turn starts once they have ended
    # (`_Wakes.next_up`).
    after: set[_Turn] = field(default_factory=set)


class _Wakes:
    """What wakes one pass, from the event that names it to the turn that answers it. An event may come from any
    thread, and the turns run on the pass's own event loop.

    The events that wait for a turn wait in a line, and a line has one woken turn at a time. A pass has one line. A
    pass whose goals have a turn each (`every`, per_goal) has a line for each goal an event names, and one more for
    the events that name no goal: the turns of two lines may run at once (`_beside`).

    What a woken turn records about another line wakes that line once the turn has ended. The turn may still be
    changing what the event names, and a turn that began meanwhile would read it half changed, find nothing to do and
    never be woken for the rest. When turns shared one line, every wake waited for the running turn in the same
    way."""

    def __init__(
        self,
        name: str,
        on: tuple[str | On, ...],
        everywhere: bool,
        per_goal: bool = False,
        apart: float | None = None,
    ) -> None:
        self.name, self.on, self.everywhere = name, frozenset(_types(on)), everywhere
        self.per_goal, self._apart = per_goal, apart
        # The types that wake it only for some of their events, with the test of each.
        self._when = {entry.event_type: entry.when for entry in on if isinstance(entry, On)}
        self.loop = asyncio.get_running_loop()
        self._stir = asyncio.Event()
        self._lock = threading.Lock()
        # The wake of each line that waits for its turn, the line that has waited longest first. A goal's line goes by
        # its id. None is the line of the events that name no goal, and the one line of a pass with no others.
        self._pending: dict[str | None, _Wake] = {}
        # When the last woken turn of a line started, kept while it holds that line's next turn back (`next_up`).
        self._woken_at: dict[str | None, float] = {}
        # The events this pass's own turns recorded, by id, the oldest first, each with the turn that recorded it.
        self._own: dict[str, _Turn] = {}
        # When the timer's turn that ran beside the events' turns last ended (`every`).
        self.timer_ended = 0.0
        # For each item, how many woken turns in a row the pass caused itself, and the types of the events that did. A
        # row ends when another's event names the item, or a turn woken for it records no event that names it and
        # wakes the pass. The timer's turn ends none: a pass whose turns are slow would then never have a row long
        # enough to stop.
        self._rows: dict[Item, tuple[int, frozenset[str]]] = {}
        # The items the pass is not woken for until the timer's next turn.
        self._stopped: frozenset[Item] = frozenset()
        # When a pass with no timer looks at everything to make up for events it did not hear: those that named an item
        # in _stopped, and those recorded before the follower heard the log. math.inf while there are none.
        self._unheard = math.inf
        # The same for what failed turns left undone: when it looks, how many failed since a look at everything worked,
        # and when the last of them failed.
        self._again, self._tries, self._failed = math.inf, 0, -math.inf

    @property
    def look_at(self) -> float:
        """When a pass with no timer looks at everything to make up for what it missed (`_Due`). math.inf: never, since
        it missed nothing. The timer of a pass that has one comes back by itself, so it does not ask."""
        return min(self._unheard, self._again)

    def log_heard(self) -> None:
        """The service hears the event log from now on. An event recorded before then woke nothing, and a look at
        everything that came first may have missed it too."""
        with self._lock:
            self._unheard = time.monotonic()
        self.stir()

    def again(self) -> None:
        """A turn failed, or a part of it or work it left behind did. Failures that go on do not put off the look that
        an earlier one waits for."""
        with self._lock:
            self._failed = now = time.monotonic()
            self._tries += 1
            again = now + retrying.wait_after(self._tries, AGAIN_FIRST, AGAIN_LONGEST).total_seconds()
            self._again = min(self._again, again) if self._again > now else again
        self.stir()

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    @property
    def apart(self) -> float:
        """The least time between the starts of two woken turns of a line. A pass can only ask for less than most."""
        return WOKEN_APART_SECONDS if self._apart is None else min(self._apart, WOKEN_APART_SECONDS)

    def lead(self) -> int:
        """Which lead of its service this copy holds, by number: the first turn of each is the timer's."""
        return 0 if self.everywhere or _lead is None else _lead.taken

    def _names(self, event: dict[str, Any]) -> bool:
        """Whether the pass named this event: its type, and for a type with a test (`On`), an event that passes it."""
        event_type = event.get("event_type")
        when = self._when.get(str(event_type))
        return event_type in self.on and (when is None or when(event))

    def recorded(self, event: dict[str, Any], turn: _Turn) -> None:
        """An event one of this pass's own turns recorded, as it was sent: a wake by it is the pass's own. turn: the
        turn that recorded it, whose events have named what this one names too."""
        if not self._names(event):
            return
        with self._lock:
            turn.named |= Woken.sent(event).items
            self._own[str(event["event_id"])] = turn
            while len(self._own) > OWN_EVENTS:
                del self._own[next(iter(self._own))]

    def hear(self, event: dict[str, Any]) -> None:
        """Wakes the pass for what this event names, when the pass named the event and this copy runs its turns. An
        event that names an item the pass keeps waking itself for wakes nothing until the timer's next turn."""
        if not self._names(event) or self.loop.is_closed() or not (self.everywhere or leads()):
            return
        named = Woken.by(event)
        with self._lock:
            if named.items & self._stopped:
                return
            recorder = self._own.get(str(event.get("event_id")))
            own = recorder is not None
            if not own:
                for item in named.items:
                    self._rows.pop(item, None)
            over = {item: self._rows[item][1] for item in named.items if own and self._row(item) >= SELF_WAKES}
            self._stopped |= over.keys()
            for item, types in over.items():
                # Each stop in the same row adds to it, so a pass that has no timer waits longer each time.
                count = self._row(item)
                wait = retrying.wait_after(count - SELF_WAKES + 1, AGAIN_FIRST, AGAIN_LONGEST)
                self._unheard = min(self._unheard, time.monotonic() + wait.total_seconds())
                self._rows[item] = count + 1, types
            if not over:
                self._wake(named, frozenset() if own else named.items, recorder)
        if over:
            self.stir()
            log.error(
                "the %s pass woke itself %s times in a row for %s, by recording %s. Events do not wake it for that "
                "again until its timer does. To fix: make its turn record an event only when it changed something",
                self.name,
                SELF_WAKES,
                # A person's email stays out of the log.
                " and ".join(
                    sorted("a person" if kind == "person" else f"{kind} {name}".strip() for kind, name in over)
                ),
                ", ".join(sorted(frozenset().union(*over.values()))),
                extra={"problem": "defect"},
            )

    def _row(self, item: Item) -> int:
        return self._rows.get(item, (0, frozenset()))[0]

    def _line(self, named: Woken) -> str | None:
        """The line an event's wake waits in: its goal's own, for a pass whose goals have a turn each. An event names
        one goal at most. One that names none, or everything, waits in the line the rest share."""
        if not self.per_goal or named.everything or len(named.goals) != 1:
            return None
        return next(iter(named.goals))

    def _wake(self, named: Woken, others: frozenset[Item], recorder: _Turn | None = None) -> None:
        """Adds what an event named to the wake of its line. recorder: the turn of this pass that recorded the event,
        for one of the pass's own."""
        line = self._line(named)
        if (wake := self._pending.get(line)) is None:
            wake = self._pending[line] = _Wake(named, others, self.loop.create_future())
        else:
            wake.woken |= named
            wake.others |= others
        # The timer's turn goes over everything, so what it records about a goal it comes back to itself: an event's
        # turn for that goal starts beside it at once (`every`, beside_timer).
        if recorder is not None and not recorder.by_timer and not recorder.over:
            wake.after.add(recorder)
        _wait_for(wake.answered, self.name)
        self.stir()

    def stir(self) -> None:
        """Ends the pass's wait, so it looks at what is next. From any thread."""
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._stir.set)

    def next_up(
        self, now: float, busy: Collection[str | None], room: int
    ) -> tuple[list[tuple[str | None, _Wake]], float]:
        """The lines whose woken turn starts now, the one that has waited longest first, each with its wake, and when
        the next may start that only the gap between a line's turns holds back (math.inf: none). busy: the lines whose
        turn runs, which wait for it to end. So does a line woken by what a turn that still runs recorded. room: how
        many more turns may run at once. A line that waits for any of these starts when a turn ends, which stirs the
        pass (`turn_done`).

        The wake is taken here, as the line is chosen. Taken when the turn began, a moment later, it could hold an
        event that came between, one a running turn recorded about this line, and the turn would begin beside that
        one."""
        lines: list[str | None] = []
        soonest = math.inf
        with self._lock:
            self._woken_at = {line: at for line, at in self._woken_at.items() if at + self.apart > now}
            for line, wake in self._pending.items():
                wake.after = {turn for turn in wake.after if not turn.over}
                if line in busy or wake.after:
                    continue
                at = self._woken_at.get(line, -math.inf) + self.apart
                if at > now:
                    soonest = min(soonest, at)
                elif len(lines) < room:
                    lines.append(line)
            starts = [(line, self._take(line)) for line in lines]
            for line in lines:
                self._woken_at[line] = now
        return starts, soonest

    def hand_on(self, wake: _Wake, goals: Collection[str]) -> None:
        """Wakes the line of each goal for what woke a turn that hands the goal on (`hand_on`). The wake is someone
        else's when an event of someone else's woke that turn, and the pass's own otherwise, so a goal handed on by a
        pass that keeps waking itself counts each such turn in its row."""
        if self.loop.is_closed() or not (self.everywhere or leads()):
            return
        with self._lock:
            for goal in sorted(goals):
                named = Woken(goals=frozenset({goal}), types=wake.woken.types)
                if named.items & self._stopped:
                    continue
                if wake.others:
                    for item in named.items:
                        self._rows.pop(item, None)
                self._wake(named, named.items if wake.others else frozenset())

    async def stirred(self, seconds: float | None) -> None:
        """Waits until an event wakes the pass, or this long. None: until one does, or its timer's turn ends."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stir.wait(), seconds)
        self._stir.clear()

    def turn_done(self, _: asyncio.Task[None]) -> None:
        """A turn that ran as work of its own ended (`_beside`), so the pass looks at what is next."""
        self._stir.set()

    def _take(self, line: str | None) -> _Wake:
        """The wake of a line, for the woken turn that answers it, taken with the lock held. Each item that only the
        pass's own events named has one more woken turn in its row."""
        wake = self._pending.pop(line)
        for item in wake.woken.items - wake.others:
            count, types = self._rows.get(item, (0, frozenset()))
            self._rows[item] = count + 1, types | wake.woken.types
        return wake

    def _taken(self, by_timer: bool, beside: bool = False) -> _Wake | None:
        """What woke the turn of a pass with one line that starts now, which it answers. The timer's turn covers
        everything, so it answers any wake, and events wake the pass for every item again. beside: the timer's turn
        runs beside the events' turns, which answer a wake sooner, so it leaves each wake to them."""
        with self._lock:
            if not by_timer:
                return self._take(None) if None in self._pending else None
            self._stopped, self._unheard = frozenset(), math.inf
            return None if beside else self._pending.pop(None, None)

    def _ended(self, wake: _Wake, named: set[Item]) -> None:
        """A woken turn ended. The row of each item it was woken for ends, unless the turn recorded an event that names
        that item and wakes the pass: only then does the pass go on waking itself for it. A turn woken for one goal
        that changes another has not. named: what the events this turn recorded named."""
        with self._lock:
            for item in list(self._rows) if wake.woken.everything else wake.woken.items:
                if item not in named:
                    self._rows.pop(item, None)

    async def turn(
        self, body: Callable[[Woken], Awaitable[Any]], by_timer: bool, beside: bool = False, taken: _Wake | None = None
    ) -> None:
        """Runs one turn, and answers the events that woke it once it ends. beside: it is the timer's turn of a pass
        whose events' turns run while it does (`every`). taken: for an event's turn that runs as work of its own, the
        wake it answers, taken when its line was chosen (`next_up`)."""
        wake, known = taken if taken is not None else self._taken(by_timer, beside), status(self.name)
        if wake is None and not by_timer:
            # Its wake was dropped before the turn began: this copy no longer runs the turns the events asked for.
            return
        said = wake.woken if wake is not None else None
        woken = Woken.on_time(said) if by_timer or said is None else said
        known.by_timer, known.by_event = known.by_timer + by_timer, known.by_event + (not by_timer)
        running, began = _Turn(self, by_timer, None if by_timer else wake), time.monotonic()
        before = _turning.set(running)
        try:
            with Work.for_deployment(self.name).run():
                await part(self.name, lambda: body(woken))
        finally:
            _turning.reset(before)
            running.over = True
            if by_timer:
                # Noted by the turn itself: its task is done before anything it calls back has run.
                self.timer_ended = time.monotonic()
            if wake is not None and not by_timer:
                self._ended(wake, running.named)
            if running.failed:
                self.again()
            elif woken.everything and self._failed < began:
                # Only a look at everything that began after the last failure makes up for it.
                self._again, self._tries = math.inf, 0
            _answer(wake)

    def drop(self) -> None:
        """Forgets the events that wait: this copy no longer runs the turns they asked for."""
        with self._lock:
            waited, self._pending = list(self._pending.values()), {}
        for wake in waited:
            _answer(wake)


def _types(on: tuple[str | On, ...]) -> tuple[str, ...]:
    """The event types a pass's `on` names, in its order."""
    return tuple(entry.event_type if isinstance(entry, On) else entry for entry in on)


def _answer(wake: _Wake | None) -> None:
    if wake is not None and not wake.answered.done():
        wake.answered.set_result(None)


@dataclass(eq=False)
class _Turn:
    """One turn of a pass that events wake."""

    wakes: _Wakes
    # Whether the timer started it.
    by_timer: bool = False
    # The wake an event's turn answers.
    wake: _Wake | None = None
    # What the events this turn recorded named, of those that wake the pass. Each turn keeps its own: the timer's turn
    # of a pass may run beside an event's turn (`every`), and what one recorded says nothing of the other.
    named: set[Item] = field(default_factory=set)
    # Whether it failed, or a part of it did (`part`).
    failed: bool = False
    # Whether it has ended.
    over: bool = False


# What wakes each pass this process runs that names event types.
_waking: list[_Wakes] = []
# The turn the running code is part of. A thread the turn starts, and work it leaves behind, have it too.
_turning: contextvars.ContextVar[_Turn | None] = contextvars.ContextVar("mh_pass_turning", default=None)


def hear(event: dict[str, Any]) -> None:
    """Wakes each pass that named this event's type (`every`), for what the event names. The follower calls it for
    each event it reads (events/following.py), from any thread."""
    for wakes in list(_waking):
        wakes.hear(event)


def log_heard() -> None:
    """The service's follower hears the event log for the first time (events/following.py). Each pass with no timer
    looks at everything again: what was recorded before now, it was not woken for."""
    for wakes in list(_waking):
        wakes.log_heard()


def recorded(event: dict[str, Any]) -> None:
    """Notes an event the running code records, which the event client calls with the event as it sends it. One
    recorded in a pass's own turn is known by its id when it comes back, so a pass that keeps waking itself is
    stopped."""
    if (turn := _turning.get()) is not None:
        turn.wakes.recorded(event, turn)


def hand_on(goals: Collection[str]) -> bool:
    """Gives each of these goals a turn of its own, for what woke the running turn, and says whether it did. A woken
    turn of a pass whose goals have a turn each (`every`, per_goal) works on the goal its events named and hands on
    the other goals they reach. Each goal's work is then done in its own line: it never waits behind another goal's,
    and its turns stay WOKEN_APART_SECONDS apart however many goals' events reach it. The turn handed on is woken for
    the goal alone, with the types of the events that woke this one.

    False for any other code, such as the timer's turn or a pass whose goals share its turns: the caller then does
    the work for these goals itself."""
    turn = _turning.get()
    if turn is None or turn.wake is None or not turn.wakes.per_goal:
        return False
    turn.wakes.hand_on(turn.wake, goals)
    return True


def woken_by() -> frozenset[str]:
    """Every event type a pass of this process named: what the follower asks for."""
    return frozenset().union(*(wakes.on for wakes in list(_waking)))


@overload
def every(
    name: str,
    seconds: float | Callable[[], float],
    turn: Callable[[Woken], Awaitable[Any]],
    everywhere: bool = False,
    *,
    on: tuple[str | On, ...],
    beside_timer: bool = False,
    per_goal: bool = False,
    apart: float | None = None,
) -> asyncio.Task[Any]: ...


@overload
def every(
    name: str,
    seconds: float | Callable[[], float],
    turn: Callable[[], Awaitable[Any]],
    everywhere: bool = False,
    *,
    why: str,
) -> asyncio.Task[Any]: ...


def every(
    name: str,
    seconds: float | Callable[[], float],
    turn: Callable[..., Awaitable[Any]],
    everywhere: bool = False,
    *,
    on: tuple[str | On, ...] = (),
    why: str = "",
    beside_timer: bool = False,
    per_goal: bool = False,
    apart: float | None = None,
) -> asyncio.Task[Any]:
    """Starts a service's own repeating work and returns its task, which the service cancels as it stops. `turn`
    runs, then the pass waits `seconds`, for as long as the service runs. seconds: a number, or a function asked
    before each wait, so a setting saved while the service runs sets the pace with no restart. Each turn is the
    deployment's own work by this name, and the turn's body names the goal it works for. A turn that fails is
    recorded and logged, and the next still runs: a pass never stops for good without anyone knowing. Each turn
    waits until this process leads its service (`lead`), unless the pass keeps this copy's own state (everywhere),
    such as a cache.

    on: the event types that wake the pass between the timer's turns, with an `On` for a type of which only some events
    do. Its turn takes a `Woken`, which says what the events named, or everything on the timer. The timer keeps its own
    clock: its next turn is due `seconds` after its last one ended, however many events came between, or sooner when
    `seconds` got shorter. Turns never overlap, so the events that arrive during one make one more between them, and
    woken turns start at least WOKEN_APART_SECONDS apart. Only the copy that leads is woken, and its first turn is the
    timer's.
    beside_timer: an event's turn runs while the timer's turn does, so a change never waits for a long timer's turn to
    end, and the timer's turn starts when it is due, whatever event's turn runs. Two timer's turns still never
    overlap, and neither do two events' turns. For a pass whose turn holds each thing it works on while it does, as
    the planner's turn holds a goal: the two turns may reach the same thing.
    per_goal: each goal has its own woken turns, so a change to one goal never waits for the turn of another. An event
    that names a goal wakes a turn for what that goal's events named. It starts at once, beside the timer's turn (as
    with beside_timer, which this includes) and beside the woken turns of other goals: at most WOKEN_AT_ONCE woken turns
    run at once, and the rest wait for one to end. A goal still has one woken turn at a time, which starts
    WOKEN_APART_SECONDS after its last at the soonest, and the events that name no goal share one more line of turns.
    A turn works on the goal its events named and hands on the other goals they reach (`hand_on`). What a woken turn
    records about another goal wakes that goal once the turn has ended, with whatever else came for that goal
    meanwhile. For a pass whose turn holds each goal it works on while it does, as the planner's does: a goal's turn
    and the timer's may reach the same goal.
    apart: the seconds between woken turns, for a pass whose turn is cheap enough to need less than
    WOKEN_APART_SECONDS.
    why: for a pass no event can wake, the reason, as a person reads it. Its turn takes nothing.

    Raises:
        WakesNotSaid: Neither was given, or both.
    """
    if bool(on) == bool(why):
        said_both = "both which events wake it and why" if on else "neither which events wake it nor why"
        raise WakesNotSaid(f"The {name} pass says {said_both} no event can.", "Give passes.every one: `on` or `why`.")
    known = status(name)
    known.on, known.why = _types(on), why

    async def kept() -> None:
        while True:
            if not everywhere:
                await leading()
            status(name).by_timer += 1
            with Work.for_deployment(name).run():
                await part(name, turn)
            await asyncio.sleep(await _pace(name, seconds))

    if not on:
        return _keep(asyncio.create_task(kept(), name=name))
    wakes = _Wakes(name, on, everywhere, per_goal, apart)
    return _begun(wakes, _Timer(wakes, seconds), turn, beside_timer or per_goal)


def on(
    name: str,
    turn: Callable[[Woken], Awaitable[Any]],
    *,
    on: tuple[str | On, ...],
    wait: Callable[[], float | None] | None = None,
    everywhere: bool = False,
    beside_timer: bool = False,
    per_goal: bool = False,
    apart: float | None = None,
) -> asyncio.Task[Any]:
    """Starts a service's own repeating work that only events wake, and returns its task, which the service cancels as
    it stops. Muxxy does work when something changed, so this is how repeating work starts. A timer (`every`) is the
    exception.

    Its first turn runs as it starts, and another each time this copy takes the lead. Each looks at everything, with
    the `Woken` a timer's turn has. After that, a turn runs for the events of the types in `on`, as `every` says: one
    turn at a time, at least WOKEN_APART_SECONDS apart, unless `beside_timer`, `per_goal` or `apart` says otherwise.
    With beside_timer, an event's turn runs beside a look at everything.

    wait: for work that also waits for a time its records hold, such as the end of a hold. It is asked after each turn,
    off the event loop, for the seconds until the next such time, or None when there is none. The pass looks at
    everything then. Each answer takes the place of the last. What is due already, and the turn left as it was, is
    looked at again WOKEN_APART_SECONDS later.

    A turn that fails is recorded and logged as in `every`. With no timer to come back to what it left undone, the pass
    looks at everything again AGAIN_FIRST later, and waits twice as long after each failure, up to AGAIN_LONGEST, until
    such a look works. A turn that works for other items meanwhile does not put that off. A turn fails when a `part` of
    it does, so a turn that goes on past a failed part needs no retry of its own. A pass that keeps waking itself for
    one item is stopped as in `every`, and looks at everything after the same growing wait.

    Raises:
        WakesNotSaid: It names no event.
        NotFollowed: Nothing in this process hears events.
    """
    if not on:
        raise WakesNotSaid(
            f"The {name} pass names no event that wakes it, and it has no timer.",
            "Name its events in `on`, or start it with passes.every and say why no event can wake it.",
        )
    if not running(FOLLOWING):
        raise NotFollowed(
            f"Nothing in this process hears events, so nothing would wake the {name} pass.",
            "Start the service's follower first (following.start), as the planner does.",
        )
    known = status(name)
    known.on, known.why = _types(on), ""
    wakes = _Wakes(name, on, everywhere, per_goal, apart)
    return _begun(wakes, _Due(wakes, wait), turn, beside_timer or per_goal)


def _begun(
    wakes: _Wakes, due: _Timer, turn: Callable[[Woken], Awaitable[Any]], beside_each_other: bool
) -> asyncio.Task[Any]:
    """Starts the turns of a pass that events wake, and has events wake it until it ends."""
    _waking.append(wakes)
    turns = _beside if beside_each_other else _turns
    task = _keep(asyncio.create_task(turns(wakes, due, turn), name=wakes.name))

    def ended(done: asyncio.Task[Any]) -> None:
        _waking.remove(wakes)
        wakes.drop()

    task.add_done_callback(ended)
    return task


class _Timer:
    """When the next look at everything of a pass that events wake is due, by its timer (`every`)."""

    # Whether a copy that takes the lead again looks at everything at once, also when no event waits.
    at_each_lead = False

    def __init__(self, wakes: _Wakes, seconds: float | Callable[[], float]) -> None:
        self._wakes, self._seconds, self._at = wakes, seconds, time.monotonic()

    @property
    def at(self) -> float:
        return self._at

    def is_due(self, now: float, lead: int) -> bool:
        """Whether the pass looks at everything now: it is due, or this copy took the lead since its last look, the
        lead numbered `lead`. What came before it took the lead was dropped."""
        return now >= self.at or (lead != self._wakes.lead() and (self._wakes.pending or self.at_each_lead))

    async def looked(self, ended: float) -> None:
        """A look at everything ended then. The next is due its pace later."""
        self._at = ended + await _pace(self._wakes.name, self._seconds)

    async def woken(self) -> None:
        """An event's turn ended. A pace that got shorter, as a saved setting makes it, holds from now. One that did
        not moves nothing."""
        self._at = min(self._at, time.monotonic() + await _pace(self._wakes.name, self._seconds))


class _Due(_Timer):
    """When the next look at everything of a pass with no timer (`on`) is due: as it starts, when something it waits
    for falls due, and when it has missed something (`_Wakes.look_at`)."""

    at_each_lead = True

    def __init__(self, wakes: _Wakes, wait: Callable[[], float | None] | None) -> None:
        def left() -> float:
            found = wait() if wait is not None else None
            return math.inf if found is None else found

        super().__init__(wakes, math.inf if wait is None else left)
        # When its last look at everything ended.
        self._looked = -math.inf

    @property
    def at(self) -> float:
        return min(self._at, self._wakes.look_at)

    async def looked(self, ended: float) -> None:
        self._looked = ended
        await self.woken()

    async def woken(self) -> None:
        """A turn ended, so the pass is asked again how long it waits, as the deployment's own work."""
        with Work.for_deployment(self._wakes.name).run():
            left = await _pace(self._wakes.name, self._seconds)
        self._at = max(time.monotonic() + left, self._looked + self._wakes.apart)


async def _turns(wakes: _Wakes, due: _Timer, turn: Callable[[Woken], Awaitable[Any]]) -> None:
    """The turns of a pass that events wake (`every`, `on`), one after another: a look at everything when it is due,
    and between them one for the events that came."""
    woken_at, lead = -math.inf, wakes.lead()
    while True:
        if not wakes.everywhere and not leads():
            wakes.drop()
            await leading()
        now = time.monotonic()
        apart = woken_at + wakes.apart
        if due.is_due(now, lead):
            lead = wakes.lead()
            await wakes.turn(turn, by_timer=True)
            await due.looked(time.monotonic())
        elif wakes.pending and now >= apart:
            woken_at = now
            await wakes.turn(turn, by_timer=False)
            await due.woken()
        else:
            next_at = min(due.at, apart) if wakes.pending else due.at
            await wakes.stirred(None if next_at == math.inf else next_at - now)
            continue
        # A pass with no wait still lets the rest of the service run.
        await asyncio.sleep(0)


def _beside_turn(wakes: _Wakes, work: Coroutine[Any, Any, None], wake: _Wake | None = None) -> asyncio.Task[None]:
    """Starts one turn of a pass as work of its own, which stirs the pass when it ends. wake: the wake an event's turn
    answers. It is answered when the work ends, also for a turn the pass stopped before it began: its wake was taken
    already, and whoever waits for it (`settled`) would wait for ever."""
    task = _keep(asyncio.create_task(work, name=wakes.name))
    task.add_done_callback(wakes.turn_done)
    task.add_done_callback(lambda _: _answer(wake))
    return task


async def _beside(wakes: _Wakes, due: _Timer, turn: Callable[[Woken], Awaitable[Any]]) -> None:
    """The turns of a pass whose turns run beside each other (beside_timer and per_goal), each as work of its own: a
    look at everything when it is due, and one for each line of events that came (`_Wakes`). A line has one turn at a
    time, so a pass with one line has one event's turn at a time, beside its timer's. The lines of a pass whose goals
    have a turn each have theirs at once, WOKEN_AT_ONCE of them at most."""
    lead = wakes.lead()
    # The timer's turn while it runs, and each line's woken turn while it does.
    timed: asyncio.Task[None] | None = None
    woken: dict[str | None, asyncio.Task[None]] = {}
    try:
        while True:
            if not wakes.everywhere and not leads():
                wakes.drop()
                await leading()
            if timed is not None and timed.done():
                # Its next turn is due from when this one ended, as it is when the turns take turns.
                timed = None
                await due.looked(wakes.timer_ended)
            if ended := [line for line, task in woken.items() if task.done()]:
                for line in ended:
                    del woken[line]
                await due.woken()
            now = time.monotonic()
            if timed is None and due.is_due(now, lead):
                lead = wakes.lead()
                timed = _beside_turn(wakes, wakes.turn(turn, by_timer=True, beside=True))
                # It answers no wake, so `settled` waits for the turn itself, as for a turn a wake started.
                _wait_for(timed, wakes.name)
            starts, next_at = wakes.next_up(now, woken.keys(), WOKEN_AT_ONCE - len(woken))
            for line, wake in starts:
                woken[line] = _beside_turn(wakes, wakes.turn(turn, by_timer=False, taken=wake), wake)
            if timed is None:
                next_at = min(next_at, due.at)
            # Until an event comes or a turn ends, or the timer's turn or a line's next one is due.
            await wakes.stirred(None if next_at == math.inf else max(0.0, next_at - time.monotonic()))
    finally:
        # The pass stops, and the turns that run with it: whoever stops the pass waits for them all.
        left = [task for task in (timed, *woken.values()) if task is not None and not task.done()]
        for task in left:
            task.cancel()
        if left:
            await asyncio.wait(left)


# How long a pass waits when its function for the pace fails: the next turn still comes.
PACE_FAILED_SECONDS = 60.0


async def _pace(name: str, seconds: float | Callable[[], float]) -> float:
    """The seconds a pass waits before its next turn: the number it was given, or what its function answers now,
    read off the event loop. A function that fails is logged under the pass's name, and the pass waits
    PACE_FAILED_SECONDS."""
    if not callable(seconds):
        return seconds
    try:
        return float(await asyncio.to_thread(seconds))
    except Exception as err:  # noqa: BLE001 - the pass goes on at a fixed pace; the next wait asks again
        log.error(
            "the pass %s could not read how long to wait: %s: %s. It waits %s seconds",
            name,
            type(err).__name__,
            err,
            PACE_FAILED_SECONDS,
            extra={"problem": "defect"},
        )
        return PACE_FAILED_SECONDS


def _claim(name: str, seconds: float) -> bool:
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO planner.pass_due AS p (name, started_at) VALUES (%s, now()) ON CONFLICT (name) DO UPDATE "
            "SET started_at = now() WHERE p.started_at <= now() - make_interval(secs => %s) RETURNING p.name",
            (name, float(seconds)),
        ).fetchone()
    return row is not None


async def due(name: str, seconds: float) -> bool:
    """Whether the work by this name is due, and takes it when it is: true once in each SECONDS, counted from when
    it last started. The start is kept in the database (`planner.pass_due`), so a restart runs nothing before its
    time, and of two planners side by side in a deploy only one runs it. Work cut short by a stop waits for its
    next time, as it did before.

    Raises:
        psycopg.Error: The database could not be read.
    """
    return await asyncio.to_thread(_claim, name, seconds)


async def when_due(name: str, seconds: float, body: Callable[[], Awaitable[Any]]) -> Any:
    """Runs one part of a turn as `part` does, once it is due (`due`): at most once in each SECONDS, whatever
    restarts come between. Returns what the body returns, or None when it is not due or failed. A failed read of
    when it last ran is recorded and logged under the part's name, and the next turn asks again."""
    try:
        taken = await due(name, seconds)
    except asyncio.CancelledError:
        raise
    except Exception as err:  # noqa: BLE001 - recorded and logged under the part's name; the turn goes on
        _Run(status(name)).ended(err)
        _part_failed()
        return None
    if not taken:
        return None
    return await part(name, body)


def running(name: str) -> list[asyncio.Task[Any]]:
    """The work started here under a name that has not ended, for a caller that waits for it."""
    return [task for task in _running if task.get_name() == name]


def stop(*tasks: asyncio.Task[Any] | None) -> None:
    """Cancels the passes a service started, as it stops."""
    for task in tasks:
        if task is not None:
            task.cancel()


async def ended(*tasks: asyncio.Task[Any] | None) -> None:
    """Stops what is still running of these and waits until each has stopped, so nothing of them reads or writes
    what the caller is about to close. A failure of one stays in its task, for whoever reads its result."""
    stop(*tasks)
    await asyncio.gather(*(task for task in tasks if task is not None), return_exceptions=True)


@overload
async def together(one: Coroutine[Any, Any, A], two: Coroutine[Any, Any, B], /) -> tuple[A, B]: ...


@overload
async def together(
    one: Coroutine[Any, Any, A], two: Coroutine[Any, Any, B], three: Coroutine[Any, Any, C], /
) -> tuple[A, B, C]: ...


@overload
async def together(*works: Coroutine[Any, Any, T]) -> tuple[T, ...]: ...


async def together(*works: Coroutine[Any, Any, Any]) -> tuple[Any, ...]:
    """Runs these side by side and gives their answers in the order named. For reads that need nothing of each
    other, such as a page's reads of one code host.

    The first to fail stops the others and waits until each has stopped, so none goes on calling another system
    for a caller that already has its failure. The failure raised is that of the earliest named that failed, as
    itself and not in a group, so a route or an activity reads its kind (errors.py) as it would of one read alone.
    With asyncio.gather, the others ran on in the background, and the failure raised was whichever came first.

    Raises:
        Exception: The failure of the earliest named that failed.
    """
    tasks: list[asyncio.Task[Any]] = []
    failure: BaseException | None = None
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(work) for work in works]
    except BaseExceptionGroup:
        failure = next(
            (task.exception() for task in tasks if task.done() and not task.cancelled() and task.exception()), None
        )
        if failure is None:
            raise
    if failure is not None:
        # Raised outside the handler, so the group does not become its context in the log.
        raise failure
    return tuple(task.result() for task in tasks)


async def first(*tasks: asyncio.Task[Any]) -> asyncio.Task[Any]:
    """Waits until one of these ends, stops the others and waits until each has stopped. Returns the one that
    ended, the earliest named when several did: its `result()` gives its answer or raises its failure. For two
    sides of one exchange, such as the two directions of a socket, where either side ending ends both."""
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        await ended(*tasks)
    return next(task for task in tasks if task in done)
