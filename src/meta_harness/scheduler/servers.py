"""The servers task sandboxes run on, and which of them has a place for the next run.

`scheduler.server` has a row for the main server and one for each server that holds only task sandboxes. Only this file
names the table.

- The look (`look`), every LOOK_SECONDS: each added server's sandbox agent says whether it is ready, its room, its
  commit and its disk (run_service/sandbox_agent.py), and hears which runs are placed there. The main server's row is
  filled here.
- The places (`places`): one admission pass gives each run a place on the server with the most free ones.
- The room (`added_room`): what the added servers hold, which the most sandboxes at once adds to the main server's
  (config/store.py max_parallel).

An added server gets a run only when it is ready, answered its last look, runs the main server's commit and is not being
removed. One that has not answered for a minute is lost: its room is out of the sum, and a run whose workflow asks
again gets a place on another (slots.ask). The main server's room is always counted, since what asks runs on it.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Any, LiteralString, NamedTuple

import psycopg

from meta_harness import clients, db, errors, outside, passes, retrying, said
from meta_harness.config import kinds
from meta_harness.costs import machine
from meta_harness.run_service import run_folders
from meta_harness.run_service.paths import deployed_commit
from meta_harness.run_service.sandbox import CONTROL, Server

log = logging.getLogger("meta_harness.scheduler")

LOOK_SECONDS = 15.0
# How long one server has to answer a look. Its client goes on trying for longer (LOOKS), so a look that fails ends here
# and is told once, by this file.
ANSWER_WITHIN = 10.0
LOOKS = retrying.Policy(attempts=100, base_seconds=1.0, cap_seconds=4.0, deadline_seconds=60.0)
# How long a server gets no run after a task sandbox did not start on it.
KEPT_OUT_MINUTES = 5
# What a server's row says when it is not ready for a reason it did not give itself.
NO_ANSWER = "it did not answer"
LOST = "it has not answered for a minute"
NOT_STARTED = "a task sandbox did not start on it"

# A server may go this long without an answer. Then its room is out of the sum, and its runs may start elsewhere.
_ANSWERS: LiteralString = "answered_at > now() - interval '1 minute'"
# A look since then found no answer: after the scheduler itself was down, a server is lost only once it was asked again.
_LOST: LiteralString = "(removed_at IS NOT NULL OR (NOT ready AND answered_at < now() - interval '1 minute'))"


@dataclass(frozen=True)
class Listed:
    """One server, as an admission pass reads it."""

    name: str
    # None: no limit, which only a main server that sets none has.
    room: int | None
    ready: bool = True
    # Whether its room counts toward the most sandboxes at once.
    counts: bool = True
    # Whether a new run may start on it.
    takes: bool = True
    lost: bool = False


class Room(NamedTuple):
    """The task sandboxes the added servers hold: those that answer and are not being removed, and all of them."""

    now: int
    every: int


class Places:
    """The free places of one admission pass, on each server. held: how many each server's runs hold, by its name.
    limit: the most sandboxes at once, over all servers."""

    def __init__(self, listed: Collection[Listed], held: Mapping[str, int], limit: int) -> None:
        rooms = [server.room for server in listed if server.counts]
        most = math.inf if None in rooms else sum(room or 0 for room in rooms)
        # A server being removed has no room in the sum, so what still runs there takes none of the other servers'
        # places. When the task policy allows fewer than the servers hold, each sandbox alive counts toward that.
        policy = limit < most
        alive = {server.name for server in listed if server.counts or (policy and not server.lost)}
        self.limit = limit
        self.free = limit - sum(count for name, count in held.items() if name in alive)
        self._servers = {server.name: server for server in listed if server.takes}
        self._left = {
            name: math.inf if server.room is None else server.room - held.get(name, 0)
            for name, server in self._servers.items()
        }

    def best(self, besides: str | None = None) -> str | None:
        """The server the next run goes to: the one with the most free places, the main server when several have as many.
        None when none is free. A main server that is not ready takes a run only when no other server can.

        besides: the server the run was on when it stopped. Its old sandbox may still run there."""
        found = [name for name, left in self._left.items() if left > 0 and name != besides]
        if self.free <= 0 or not found:
            return None
        return max(found, key=lambda name: (self._servers[name].ready, self._left[name], name == CONTROL))

    def in_use(self) -> int:
        """How many sandboxes are in use when none is free: the limit, or fewer while a server that holds more is not
        ready."""
        return self.limit - max(self.free, 0)

    def take(self, name: str) -> None:
        """Counts a place this pass gave on the server."""
        self.free -= 1
        self._left[name] -= 1


def places(held: Mapping[str, int], limit: int) -> Places:
    """The places of a pass that starts now (Places)."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            f"SELECT name, coalesce(room, 0), ready, coalesce({_ANSWERS}, false) AND emptying_at IS NULL "
            "AND removed_at IS NULL, commit, "
            f"coalesce({_LOST}, false) FROM scheduler.server"
        ).fetchall()
    here = next((row for row in rows if row[0] == CONTROL), None)
    commit = here[4] if here else ""
    listed = [Listed(CONTROL, kinds.sandbox_ceiling(), ready=here is None or here[2])]
    for name, room, ready, counts, runs, lost in rows:
        if name != CONTROL:
            listed.append(Listed(name, room, ready, counts, takes=ready and counts and runs == commit != "", lost=lost))
    return Places(listed, held, limit)


def add(name: str, address: str) -> None:
    """Tells the scheduler of a server that holds only task sandboxes, new or made again under its name. address: where
    its sandbox agent answers. It gets its first run once a look finds it ready."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO scheduler.server (name, address) VALUES (%s, %s) ON CONFLICT (name) DO UPDATE SET "
            "address = EXCLUDED.address, created_at = now(), ready = false, why = '', answered_at = NULL, "
            "start_failed_at = NULL, emptying_at = NULL, removed_at = NULL",
            (name, address),
        )


def remove(name: str) -> None:
    """Records that an added server is gone. Its runs, if any are left, start again elsewhere (slots.ask)."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE scheduler.server SET ready = false, removed_at = now() WHERE name = %s AND name <> %s",
            (name, CONTROL),
        )


def added_room() -> Room:
    """The room of the added servers (Room). A deployment that has no key for them has none, so it reads nothing."""
    if not clients.has_servers_key():
        return Room(0, 0)
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            f"SELECT coalesce(sum(room) FILTER (WHERE {_ANSWERS} AND emptying_at IS NULL), 0), coalesce(sum(room), 0) "
            "FROM scheduler.server WHERE name <> %s AND removed_at IS NULL",
            (CONTROL,),
        ).fetchone()
    return Room(int(row[0]), int(row[1])) if row else Room(0, 0)


def lost(conn: psycopg.Connection) -> list[str]:
    """The added servers that stopped answering: every try to ask one has failed for a minute, or it is gone."""
    rows = conn.execute(f"SELECT name FROM scheduler.server WHERE name <> %s AND {_LOST}", (CONTROL,)).fetchall()
    return [row[0] for row in rows]


def named(conn: psycopg.Connection, name: str | None) -> Server | None:
    """The added server of this name, with where its agent answers. None for the main server."""
    if not name or name == CONTROL:
        return None
    row = conn.execute("SELECT address FROM scheduler.server WHERE name = %s", (name,)).fetchone()
    return Server(name, (row[0] if row else None) or "")


def start_failed(conn: psycopg.Connection, name: str, why: str) -> None:
    """A task sandbox did not start on an added server, so it gets no new run until a look finds it ready again
    KEPT_OUT_MINUTES later at the soonest. One server's trouble then costs a run one start, and not all five."""
    changed = conn.execute(
        "UPDATE scheduler.server SET ready = false, why = %s, start_failed_at = now() WHERE name = %s AND name <> %s",
        (f"{NOT_STARTED}: {why}", name, CONTROL),
    )
    if changed.rowcount:
        log.error(
            "a task sandbox did not start on server %s, so it gets no new run for %d minutes: %s. Its runs start on "
            "another server. If this comes again, look at the log of mh-sandbox-agent on that server",
            name,
            KEPT_OUT_MINUTES,
            why,
            extra={"problem": "outside"},
        )


def tell_moved(events: Any, run_id: str, task_id: str | None, was_on: str, now_on: str) -> None:
    """Records that a run starts again on another server, since the one it was on stopped."""
    payload = {"from_server": was_on, "to_server": now_on, "said": said.served(None, "run_moved")}
    events.emit("run_moved", payload, task_id=task_id, run_id=run_id, actor="scheduler")


async def look(placed: Mapping[str, Collection[str]]) -> None:
    """Asks every server how it is, side by side, and keeps what each says. placed: the runs that hold a place on each
    added server, by its name, all of them as they were just read: its agent removes what it has of any other run."""

    def asks(server: Server) -> Callable[[], Awaitable[None]]:
        return lambda: _look_at(server, placed.get(server.name, ()))

    added = await asyncio.to_thread(_added)
    # One server's answer that cannot be kept stops no other's.
    await passes.together(
        passes.part("main server look", _look_here), *(passes.part("added server look", asks(s)) for s in added)
    )


def _added() -> list[Server]:
    """The added servers that are not removed."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT name, address FROM scheduler.server WHERE name <> %s AND removed_at IS NULL ORDER BY name",
            (CONTROL,),
        ).fetchall()
    return [Server(name, address or "") for name, address in rows]


async def _look_here() -> None:
    """Fills the main server's row. The scheduler may not use Docker (deploy/vm/boot.sh, mh-svc), so whether a sandbox
    can start here is what the last ones showed (outside.py, sandbox_host)."""

    def keep() -> None:
        free, total = run_folders.disk()
        down = outside.observed().is_down("sandbox_host")
        why = "task sandboxes do not start on it" if down else run_folders.too_full(free, total)
        with db.session(autocommit=True) as conn:
            size = machine.last(conn)
            conn.execute(
                "INSERT INTO scheduler.server AS kept (name, machine_type, room, commit, ready, why, disk_free_bytes, "
                "disk_bytes, answered_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now()) "
                "ON CONFLICT (name) DO UPDATE SET machine_type = EXCLUDED.machine_type, room = EXCLUDED.room, "
                "commit = EXCLUDED.commit, ready = EXCLUDED.ready, why = EXCLUDED.why, "
                "disk_free_bytes = EXCLUDED.disk_free_bytes, disk_bytes = EXCLUDED.disk_bytes, "
                "answered_at = EXCLUDED.answered_at",
                (
                    CONTROL,
                    size.machine_type if size else "",
                    kinds.sandbox_ceiling(),
                    deployed_commit() or "",
                    not why,
                    why,
                    free,
                    total,
                ),
            )

    await asyncio.to_thread(keep)


async def _look_at(server: Server, runs: Collection[str]) -> None:
    """Asks one added server's agent how it is. One that does not answer gets no new run until it does."""
    try:
        async with asyncio.timeout(ANSWER_WITHIN), clients.sandbox_agent(server, LOOKS) as agent:
            found = await agent.look(sorted(runs))
    except TimeoutError:
        await asyncio.to_thread(_silent, server.name, "no answer in time")
    except errors.MuxxyError as err:
        await asyncio.to_thread(_silent, server.name, str(err))
    else:
        await asyncio.to_thread(_answered, server.name, found)


def _silent(name: str, err: str) -> None:
    """Keeps that a look found no answer. Once that has lasted a minute it is told, once: the words kept then say
    that it was."""
    with db.session(autocommit=True) as conn, conn.transaction():
        row = conn.execute(
            f"SELECT why, coalesce(NOT ({_ANSWERS}), false) FROM scheduler.server WHERE name = %s FOR UPDATE", (name,)
        ).fetchone()
        if row is None:
            return
        before, is_lost = row
        conn.execute(
            "UPDATE scheduler.server SET ready = false, why = %s WHERE name = %s",
            (LOST if is_lost else NO_ANSWER, name),
        )
    if is_lost and before != LOST:
        log.error(
            "server %s has not answered for a minute, so it gets no task sandboxes and its runs start again on another "
            "server: %s. Look at the server in Google Cloud, and start it again if it stopped",
            name,
            err,
            extra={"problem": "outside"},
        )


def _answered(name: str, found: Mapping[str, Any]) -> None:
    """Keeps what a server said of itself. One that a task sandbox did not start on lately stays out all the same."""
    told = said.capped(str(found["why"]))
    with db.session(autocommit=True) as conn, conn.transaction():
        row = conn.execute(
            "SELECT ready, why, coalesce(start_failed_at > now() - make_interval(mins => %s), false) "
            "FROM scheduler.server WHERE name = %s FOR UPDATE",
            (KEPT_OUT_MINUTES, name),
        ).fetchone()
        if row is None:
            return
        was_ready, before, kept_out = row
        ready = bool(found["ready"]) and not kept_out
        stays_out = (before if before.startswith(NOT_STARTED) else NOT_STARTED) if kept_out else ""
        conn.execute(
            "UPDATE scheduler.server SET ready = %s, why = %s, room = %s, commit = %s, "
            "machine_type = coalesce(nullif(%s, ''), machine_type), disk_free_bytes = %s, disk_bytes = %s, "
            "answered_at = now(), start_failed_at = CASE WHEN %s THEN start_failed_at END WHERE name = %s",
            (
                ready,
                told or stays_out,
                found["room"],
                found["commit"],
                found["machine_type"],
                found["disk_free_bytes"],
                found["disk_bytes"],
                kept_out,
                name,
            ),
        )
    if told and told != before:
        log.error(
            "server %s is not ready, so it gets no new task sandboxes: %s. It gets them again once that is fixed",
            name,
            told,
            extra={"problem": "outside"},
        )
    elif ready and not was_ready:
        log.info("server %s is ready for task sandboxes", name)
