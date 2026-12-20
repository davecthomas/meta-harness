"""Every piece of background work a service starts (AGENTS.md).

A service starts a pass that repeats with `every`, and a piece of work behind a request with `once`. Work whose
answer the caller waits for, beside other work or under a time limit, starts with `awaited`. Reads that need
nothing of each other run side by side in `together`, which stops the rest when one fails. A part of
a turn that must not stop the parts after it runs in `part`. Each runs
under this module's care: it is named, its failure is caught, logged as that pass's own problem and kept, and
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
it starts. Its `every` and `once` work waits until it leads, and so does other work that must not run twice, through
`leading` (the planner's goal lock and its requests that change something). Work that keeps this copy's own state,
such as a cache or a claim this copy holds, runs in every copy (`everywhere`). A copy lets its lead go only once all
it started has ended (`resign`), and the next copy takes over what it left before it changes anything. A process
that never bid, such as a test's or a command's, leads at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any, TypeVar, overload

from meta_harness import db, display, errors, said
from meta_harness.work import Work

A = TypeVar("A")
B = TypeVar("B")
T = TypeVar("T")

# How long a pass that died is left before it is started again.
RESTART_SECONDS = 30.0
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
        }


_statuses: dict[str, Status] = {}
# Tasks this module started, held so none is collected while it runs.
_running: set[asyncio.Task[Any]] = set()
# The work `once` started, each numbered in the order it started (`mark`), which `settled` waits for. A test's
# clients run their apps on threads of their own, so the numbers come from one counter that never hands out one
# number twice.
_behind: dict[asyncio.Task[Any], int] = {}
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
    and logged under the part's own name, and None is returned."""
    try:
        return await run(name, body)
    except Exception:  # noqa: BLE001 - recorded and logged by run; the turn goes on
        return None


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
        bid.now.set()
        log.info("this %s leads: it does the %s's own work", bid.service, bid.service)
        while await asyncio.to_thread(_holds, bid.conn):
            await asyncio.sleep(LEAD_CHECK_SECONDS)
    except asyncio.CancelledError:
        raise
    except BaseException:
        await _let_go(bid)
        raise
    await _let_go(bid)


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

    global _started
    task = _keep(asyncio.create_task(part(name, body), name=name))
    _started = number = next(_numbers)
    _behind[task] = number
    task.add_done_callback(lambda done: _behind.pop(done, None))
    # Work cancelled before it began, such as work waiting for a lead its service stopped before it took, never ran.
    task.add_done_callback(lambda done: work.close() if done.cancelled() else None)
    return task


def mark() -> int:
    """How much work `once` has started so far: what `settled` waits for is the work started after a mark."""
    return _started


async def settled(seconds: float = SETTLE_SECONDS, since: int = 0) -> None:
    """Waits until the work `once` started on this event loop after the mark `since` has ended, work it started in
    turn included, so a caller reads the state a request promised and not one half written. Work started before the
    mark, such as a listener a service starts for its whole life, is not waited for. The tests' clients wait for it
    after each request (tests/settling.py): a request that answered before its work behind it was done made a
    test's next read pass or fail by timing.

    Raises:
        TimeoutError: Work was still running after SECONDS; the message names it.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    me = asyncio.current_task()

    def pending() -> list[asyncio.Task[Any]]:
        return [
            t for t, at in list(_behind.items()) if at > since and not t.done() and t is not me and t.get_loop() is loop
        ]

    while waiting := pending():
        left = deadline - loop.time()
        if left <= 0:
            names = ", ".join(sorted({task.get_name() for task in waiting}))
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


def every(
    name: str,
    seconds: float | Callable[[], float],
    turn: Callable[[], Awaitable[Any]],
    everywhere: bool = False,
) -> asyncio.Task[Any]:
    """Starts a service's own repeating work and returns its task, which the service cancels as it stops. `turn`
    runs, then the pass waits `seconds`, for as long as the service runs. seconds: a number, or a function asked
    before each wait, so a setting saved while the service runs sets the pace with no restart. Each turn is the
    deployment's own work by this name, and the turn's body names the goal it works for. A turn that fails is
    recorded and logged, and the next still runs: a pass never stops for good without anyone knowing. Each turn
    waits until this process leads its service (`lead`), unless the pass keeps this copy's own state (everywhere),
    such as a cache."""

    async def kept() -> None:
        while True:
            if not everywhere:
                await leading()
            with Work.for_deployment(name).run():
                await part(name, turn)
            await asyncio.sleep(await _pace(name, seconds))

    return _keep(asyncio.create_task(kept(), name=name))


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
