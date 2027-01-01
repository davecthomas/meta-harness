"""The servers task sandboxes run on, and which of them has a place for the next run.

`scheduler.server` has a row for the main server and one for each server that holds only task sandboxes. Only this file
names the table.

- The look (`look`): each added server's sandbox agent says whether it is ready, its room, its commit and its disk
  (run_service/sandbox_agent.py), and hears which runs are placed there. The main server's row is filled here. A look
  follows each change of what runs, and while there is an added server another comes every LOOK_SECONDS (`until_look`).
- The places (`places`): one admission pass gives each run a place on the server with the most free ones.
- The room (`added_room`): what the added servers hold, which the most sandboxes at once adds to the main server's
  (config/store.py max_parallel).
- The changes (`tell_changes`): after each look, one event for each server that stands otherwise than when that was last
  told. It wakes what adds and removes servers (costs/autoscale.py), which reads them here (`added`). A deploy's command
  tells a server it adds or removes the same way, which starts the looks (`was_added`).

An added server gets a run only when it is ready, answered its last look, runs the main server's commit and is not being
removed. It never gets more than its room, and what it holds of runs that left it counts until it is gone. One whose
looks have all failed for a minute is lost: its room is out of the sum, and a run whose workflow asks again gets a place
on another (slots.ask). One that answers that it is not ready is not lost: its runs go on there. The main server's room
is always counted, since what asks runs on it.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, LiteralString, NamedTuple

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel, ValidationError

from meta_harness import clients, db, errors, outside, passes, retrying, said
from meta_harness.config import kinds
from meta_harness.costs import machine
from meta_harness.run_service import run_folders
from meta_harness.run_service.paths import deployed_commit
from meta_harness.run_service.sandbox import CONTROL, Server
from meta_harness.run_service.shared import server_said

log = logging.getLogger("meta_harness.scheduler")

LOOK_SECONDS = 15.0
# How long one server has to answer a look. Its client goes on trying for longer (LOOKS), so a look that fails ends here
# and is told once, by this file.
ANSWER_WITHIN = 10.0
LOOKS = retrying.Policy(attempts=100, base_seconds=1.0, cap_seconds=4.0, deadline_seconds=60.0)
# How long a server gets no run after a task sandbox did not start on it.
KEPT_OUT_MINUTES = 5
# What a server's row says when it is not ready for a reason it did not give itself.
NO_ANSWER = "it gave no usable answer"
LOST = "it has given no usable answer for a minute"
NOT_STARTED = "a task sandbox did not start on it"

# A server may go this long without an answer. Then its room is out of the sum, and its runs may start elsewhere.
_ANSWERS: LiteralString = "answered_at > now() - interval '1 minute'"
# Every look has failed for a minute, from the first that did to the last. Not until now: after the scheduler itself was
# down, a server is lost only once it was asked again for as long (_silent).
_LOST: LiteralString = "(removed_at IS NOT NULL OR coalesce(silent_at - silent_since >= interval '1 minute', false))"
# How many places are held on the server: by runs, or kept there for a task's first run (slots.py).
_PLACES_HELD: LiteralString = (
    "SELECT count(*) FROM scheduler.sandbox_slot slot WHERE slot.server = server.name "
    "AND slot.given_at IS NOT NULL AND slot.released_at IS NULL"
)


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
    # The runs that have something on it, whether or not they still hold a place there.
    holds: Collection[str] = ()


# How a server stands, for people (shown).
State = Literal["ready", "starting", "updating", "finishing", "not_answering", "not_ready"]
# Why a server that was ready takes no run when no look was made for a minute, as while the scheduler is down.
NOT_HEARD = "Muxxy has not heard from it for a minute"
# Why no added server takes a run while the main server's commit is not known, as on a laptop.
NO_VERSION = "Muxxy does not know which version the main server runs"
# Whether a server answers, for people: one that answered within a minute until its looks began to fail does until it
# is lost. After a minute with no look at all, only an answer says so.
_HEARD: LiteralString = (
    f"coalesce({_ANSWERS} OR (silent_at > now() - interval '1 minute' "
    "AND silent_since < answered_at + interval '1 minute'), false)"
)


class Shown(NamedTuple):
    """One server as a person reads it. key: its name in the slots (slots.Held.server). why: said only when it is not
    ready, "" for every other state."""

    key: str
    name: str
    machine_type: str
    # None: no limit, for a main server that sets none, or not said yet, for one that is starting.
    room: int | None
    state: State
    why: str


# What the event that tells of a server's state says of one that is gone.
REMOVED = "removed"


class Added(NamedTuple):
    """An added server that is not removed, for what adds and removes them (costs/autoscale.py). state: as a person reads
    it (shown). emptying: it is to be removed, and gets no new run. runs: how many hold a place on it. created_at: when
    Muxxy was told of it. unready_since: since when it has not been Ready, None while it is."""

    name: str
    machine_type: str
    room: int | None
    state: State
    emptying: bool
    runs: int
    created_at: datetime
    unready_since: datetime | None = None


class Room(NamedTuple):
    """The task sandboxes the added servers hold: those that answer and are not being removed, and all of them. servers:
    how many added servers there are."""

    now: int
    every: int
    servers: int


class Places:
    """The free places of one admission pass, on each server. held: the runs that hold a place on each server, by its
    name. limit: the most sandboxes at once, over all servers.

    A place is free on a server only when neither a run that holds one there nor a sandbox left there takes it. The
    limit counts the places held."""

    def __init__(self, listed: Collection[Listed], held: Mapping[str, Collection[str]], limit: int) -> None:
        rooms = [server.room for server in listed if server.counts]
        most = math.inf if None in rooms else sum(room or 0 for room in rooms)
        # A server being removed has no room in the sum, so what still runs there takes none of the other servers'
        # places. When the task policy allows fewer than the servers hold, each sandbox alive counts toward that.
        policy = limit < most
        alive = {server.name for server in listed if server.counts or (policy and not server.lost)}
        self.limit = limit
        self.free = limit - sum(len(runs) for name, runs in held.items() if name in alive)
        self._servers = {server.name: server for server in listed if server.takes}
        self._left = {
            name: math.inf if server.room is None else server.room - len({*held.get(name, ()), *server.holds})
            for name, server in self._servers.items()
        }

    def best(self, *besides: str | None) -> str | None:
        """The server the next run goes to: the one with the most free places, the main server when several have as many.
        None when none is free. A main server that is not ready takes a run only when no other server can.

        besides: the server the run was on when it stopped, where its old sandbox may still run, and each its sandbox
        did not start on."""
        found = [name for name, left in self._left.items() if left > 0 and name not in besides]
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


def places(held: Mapping[str, Collection[str]], limit: int) -> Places:
    """The places of a pass that starts now (Places)."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            f"SELECT name, coalesce(room, 0), ready, coalesce({_ANSWERS}, false) AND emptying_at IS NULL "
            "AND removed_at IS NULL, commit, "
            f"{_LOST}, coalesce(holds, '{{}}') FROM scheduler.server"
        ).fetchall()
    here = next((row for row in rows if row[0] == CONTROL), None)
    commit = here[4] if here else ""
    listed = [Listed(CONTROL, kinds.sandbox_ceiling(), ready=here is None or here[2])]
    for name, room, ready, counts, runs, lost, holds in rows:
        if name != CONTROL:
            takes = _takes(ready, counts, runs, commit)
            listed.append(Listed(name, room, ready, counts, takes=takes, lost=lost, holds=holds))
    return Places(listed, held, limit)


def _takes(ready: bool, counts: bool, commit: str, main: str) -> bool:
    """Whether a new run may start on an added server: it is ready, it answers and is not being removed (counts), and it
    runs the main server's commit, which has to be known. A person is told Ready by the same rule (shown)."""
    return ready and counts and commit == main != ""


def shown(conn: psycopg.Connection, holding: Collection[str] = ()) -> list[Shown]:
    """Each server, for people: the main server first, then the others by number.

    holding: the servers a run holds a place on, by name. One of those that is removed, or has no row at all, is listed
    too, as Not answering: its runs are about to start again elsewhere. So every place held is on a server listed.

    A server has one state, the first of these that holds, so a state is never said while one before it makes it
    untrue:

    1. Not answering: it is lost (_LOST), so its runs start again elsewhere, whatever its row last said of it. One that
       has never answered is not said to have stopped: its looks fail while it starts.
    2. Finishing its tasks: it is being removed, and gets no new run whatever else it is.
    3. Starting: it has never answered.
    4. Updating: it runs another commit than the main server. What it lacks meanwhile is part of the update.
    5. Ready: a new run may start on it, by the rule `places` gives runs by (_takes).
    6. Not ready, with why.

    The main server is only ready or not. Before its first look it has no row, and is shown as `places` reads it.

    Ready differs from `places` in two cases, on purpose. After a look that failed, and after a task sandbox that did not
    start on it, a server gets no new run for a while, and Muxxy handles both by itself. So a person sees the server as
    it would be without them, until it is lost."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "SELECT name, machine_type, room, commit, ready, why, answered_at IS NOT NULL AS has_answered, "
            "emptying_at IS NOT NULL AS emptying, removed_at IS NOT NULL AS removed, "
            f"{_LOST} AS lost, {_HEARD} AS heard, coalesce(disk_free_bytes, 0) AS free, "
            "coalesce(disk_bytes, 0) AS disk FROM scheduler.server WHERE removed_at IS NULL OR name = ANY(%s)",
            (list(holding),),
        ).fetchall()
    known = {row["name"]: row for row in rows}
    main = known[CONTROL]["commit"] if CONTROL in known else ""
    found = [
        Shown(name, server_said(name), row["machine_type"], row["room"], *_stands(row, main))
        for name, row in known.items()
    ]
    if CONTROL not in known:
        found.append(Shown(CONTROL, server_said(CONTROL), "", kinds.sandbox_ceiling(), "ready", ""))
    found += [Shown(name, server_said(name), "", None, "not_answering", "") for name in {*holding} - {CONTROL, *known}]
    # A longer number is a larger one, so Server 10 comes after Server 9.
    return sorted(found, key=lambda server: (server.key != CONTROL, len(server.key), server.key))


def _stands(row: dict[str, Any], main: str) -> tuple[State, str]:
    """The state of one server's row, with why for one that is not ready (shown). main: the main server's commit, "" when
    it is not known."""
    ready, why, commit = row["ready"], row["why"], row["commit"]
    if row["name"] == CONTROL:
        return ("ready", "") if ready else ("not_ready", why)
    if row["removed"] or (row["lost"] and row["has_answered"]):
        return "not_answering", ""
    if row["emptying"]:
        return "finishing", ""
    if not row["has_answered"]:
        return "starting", ""
    if main and commit != main:
        return "updating", ""
    if why == NO_ANSWER or why.startswith(NOT_STARTED):
        why = run_folders.too_full(row["free"], row["disk"])
        ready = not why
    if _takes(ready, row["heard"], commit, main):
        return "ready", ""
    return "not_ready", why or (NO_VERSION if row["heard"] else NOT_HEARD)


def add(name: str, address: str, machine_type: str = "") -> bool:
    """Tells the scheduler of a server that holds only task sandboxes, new or made again under the name of one that was
    removed. address: where its sandbox agent answers. It gets its first run once a look finds it ready. machine_type:
    what it was made with, until it says so itself. Returns False, and changes nothing, for a name whose server is still
    there: runs may be on it."""
    with db.session(autocommit=True) as conn, conn.transaction():
        conn.execute("DELETE FROM scheduler.server WHERE name = %s AND removed_at IS NOT NULL", (name,))
        added = conn.execute(
            "INSERT INTO scheduler.server (name, address, machine_type) VALUES (%s, %s, %s) "
            "ON CONFLICT (name) DO NOTHING",
            (name, address, machine_type),
        )
    return added.rowcount > 0


def remove(name: str) -> None:
    """Records that an added server is gone. Its runs, if any are left, start again elsewhere (slots.ask)."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE scheduler.server SET removed_at = now() WHERE name = %s AND name <> %s AND removed_at IS NULL",
            (name, CONTROL),
        )


class StillAnswers(errors.OutsideError, RuntimeError):
    """A deploy says a server is gone that still answers, and that nobody asked to remove."""


def there_are(found: Mapping[str, tuple[str, str]]) -> None:
    """Records which added servers there are, as a deploy found them on Google Cloud: each name with its address and its
    machine type. One that is new is added, and one that is not among them is gone. Nothing else of a server changes.

    Raises:
        StillAnswers: One that no ask removes is not among them, and answered in the last minute. Its runs would start
            again elsewhere for nothing, so nothing is recorded: Google Cloud's list was wrong, or that server was
            deleted just now.
    """
    with db.session(autocommit=True) as conn:
        still = conn.execute(
            "SELECT name FROM scheduler.server WHERE name <> %s AND NOT name = ANY(%s) AND removed_at IS NULL "
            f"AND emptying_at IS NULL AND {_ANSWERS} ORDER BY name",
            (CONTROL, list(found)),
        ).fetchall()
    if still:
        listed = ", ".join(server_said(name) for name in sorted(found)) or "no server that holds only task sandboxes"
        one = len(still) == 1
        raise StillAnswers(
            f"Google Cloud listed {listed}, but {', '.join(server_said(name) for (name,) in still)} still "
            f"{'answers' if one else 'answer'}. Muxxy kept its list of servers as it was.",
            f"Run the deploy again. If you deleted {'that server' if one else 'those servers'}, wait a minute first.",
        )
    for server in _added():
        if server.name not in found:
            remove(server.name)
    for name, (address, machine_type) in found.items():
        add(name, address, machine_type)


def keep_only(conn: psycopg.Connection, names: Collection[str] | None) -> None:
    """Gives every added server not named no new run from now on, since a deploy is to remove it, and lets each named one
    take runs again. None: no server is to go."""
    conn.execute(
        "UPDATE scheduler.server SET emptying_at = CASE WHEN %(all)s OR name = ANY(%(names)s) THEN NULL "
        "ELSE coalesce(emptying_at, now()) END WHERE name <> %(control)s AND removed_at IS NULL",
        {"all": names is None, "names": list(names or ()), "control": CONTROL},
    )


def emptied(conn: psycopg.Connection) -> bool:
    """Whether no server that is to be removed holds a run, so a deploy that removes them stops no task."""
    row = conn.execute(
        f"SELECT 1 FROM scheduler.server WHERE emptying_at IS NOT NULL AND removed_at IS NULL AND ({_PLACES_HELD}) > 0"
    ).fetchone()
    return row is None


def added_room() -> Room:
    """The room of the added servers (Room). A deployment that has no key for them has none, so it reads nothing."""
    if not clients.has_servers_key():
        return Room(0, 0, 0)
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            f"SELECT coalesce(sum(room) FILTER (WHERE {_ANSWERS} AND emptying_at IS NULL), 0), "
            "coalesce(sum(room), 0), count(*) FROM scheduler.server WHERE name <> %s AND removed_at IS NULL",
            (CONTROL,),
        ).fetchone()
    return Room(int(row[0]), int(row[1]), int(row[2])) if row else Room(0, 0, 0)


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


def may_hold(conn: psycopg.Connection, name: str | None, run_id: str) -> None:
    """A run gave its place on an added server back, and its sandbox may still be there. It takes a place until the next
    look says what the server holds. name: None for the main server, whose places are its runs' alone."""
    conn.execute(
        "UPDATE scheduler.server SET holds = array_append(array_remove(holds, %s), %s) WHERE name = %s",
        (run_id, run_id, name),
    )


def start_failed(conn: psycopg.Connection, name: str, why: str) -> None:
    """A task sandbox did not start on an added server, for a cause that is the server's own. It gets no new run until a
    look finds it ready again KEPT_OUT_MINUTES later at the soonest. One server's trouble then costs a run one start,
    and not all five."""
    changed = conn.execute(
        "UPDATE scheduler.server SET ready = false, why = %s, start_failed_at = now() WHERE name = %s",
        (f"{NOT_STARTED}: {why}", name),
    )
    if changed.rowcount:
        log.error(
            "a task sandbox did not start on server %s, so it gets no new run for %d minutes: %s. Its runs start on "
            "another server. If this comes again, look at the log of mh-sandbox-agent on that server",
            name,
            KEPT_OUT_MINUTES,
            why.rstrip("."),
            extra={"problem": "outside"},
        )


def tell_moved(events: Any, run_id: str, task_id: str | None, was_on: str, now_on: str) -> None:
    """Records that a run starts again on another server, since the one it was on stopped or was removed."""
    payload = {"from_server": was_on, "to_server": now_on, "said": said.served(None, "run_moved")}
    events.emit("run_moved", payload, task_id=task_id, run_id=run_id, actor="scheduler")


def was_added(event: dict[str, Any]) -> bool:
    """Whether a `server_state_changed` event says that a server was added, so it is to be looked at. Every other change
    of a server's state is one a look found."""
    return (event.get("payload") or {}).get("state") == "starting"


def until_look() -> float | None:
    """The seconds until the added servers are asked again, None while there is none. A server that stops tells nobody, so
    each is asked for as long as it is there."""
    with db.session(autocommit=True) as conn:
        return LOOK_SECONDS if added_names(conn) else None


def tell_changes(events: Any) -> None:
    """Tells each change of a server's state since the last look: one `server_state_changed` for each server that stands
    otherwise than when that was last told, by what a person reads of it (shown), or that is gone. The state told last is
    in the server's row, so a scheduler that starts tells what changed while none ran. The main server's first state is
    kept and not told, since nothing changed."""
    changed = []
    with db.session(autocommit=True) as conn, conn.transaction():
        stands: dict[str, str] = {server.key: server.state for server in shown(conn)}
        rows = conn.execute(
            "SELECT name, state, removed_at IS NOT NULL FROM scheduler.server ORDER BY length(name), name FOR UPDATE"
        ).fetchall()
        for name, told, removed in rows:
            now = REMOVED if removed else stands.get(name, told)
            if now == told:
                continue
            conn.execute(
                "UPDATE scheduler.server SET state = %(now)s, "
                # One that is to be removed is as ready as it was, until a look below finds it well again.
                "unready_since = CASE WHEN %(now)s = 'ready' THEN NULL WHEN %(now)s = 'finishing' THEN unready_since "
                "ELSE coalesce(unready_since, now()) END WHERE name = %(name)s",
                {"now": now, "name": name},
            )
            if told or name != CONTROL:
                changed.append({"server": name, "state": now, "from_state": told})
        # A server being replaced that is well again needs no other in its place.
        conn.execute(
            "UPDATE scheduler.server SET unready_since = NULL WHERE emptying_at IS NOT NULL AND ready "
            "AND commit = (SELECT commit FROM scheduler.server WHERE name = %s)",
            (CONTROL,),
        )
    for payload in changed:
        events.emit("server_state_changed", payload, actor="scheduler")


async def look(placed: Mapping[str, Collection[str]]) -> list[str]:
    """Asks every server how it is, side by side, and keeps what each says. placed: the runs that hold a place on each
    added server, by its name, all of them as they were just read: its agent removes what it has of any other run.
    Returns the added servers that may take a run now and could not before this look (_answered)."""

    def asks(server: Server) -> Callable[[], Awaitable[bool]]:
        return lambda: _look_at(server, placed.get(server.name, ()))

    added = await asyncio.to_thread(_added)
    # One server's answer that cannot be kept stops no other's.
    _, *roomier = await passes.together(
        passes.part("main server look", _look_here), *(passes.part("added server look", asks(s)) for s in added)
    )
    return [server.name for server, more in zip(added, roomier, strict=True) if more]


def _added() -> list[Server]:
    """The added servers that are not removed."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT name, address FROM scheduler.server WHERE name <> %s AND removed_at IS NULL ORDER BY name",
            (CONTROL,),
        ).fetchall()
    return [Server(name, address or "") for name, address in rows]


def added(conn: psycopg.Connection) -> list[Added]:
    """Each added server that is not removed, by number."""
    stands = {server.key: server for server in shown(conn)}
    rows = conn.execute(
        f"SELECT name, emptying_at IS NOT NULL, ({_PLACES_HELD}), created_at, unready_since "
        "FROM scheduler.server WHERE name <> %s AND removed_at IS NULL ORDER BY length(name), name",
        (CONTROL,),
    ).fetchall()
    return [
        Added(name, stands[name].machine_type, stands[name].room, stands[name].state, *rest)
        for name, *rest in rows
        # One added since the read above is in the next.
        if name in stands
    ]


def names_used(conn: psycopg.Connection) -> list[str]:
    """The name of every added server there ever was, removed ones among them: its number is never used again."""
    rows = conn.execute("SELECT name FROM scheduler.server WHERE name <> %s", (CONTROL,)).fetchall()
    return [name for (name,) in rows]


def disk_gib(conn: psycopg.Connection) -> float:
    """The disk the main server's row measures, in GiB; 0 before its first look."""
    row = conn.execute("SELECT coalesce(disk_bytes, 0) FROM scheduler.server WHERE name = %s", (CONTROL,)).fetchone()
    return row[0] / 1024**3 if row else 0.0


def added_names(conn: psycopg.Connection) -> list[str]:
    """The names of the added servers that are not removed, by number."""
    rows = conn.execute(
        "SELECT name FROM scheduler.server WHERE name <> %s AND removed_at IS NULL ORDER BY length(name), name",
        (CONTROL,),
    ).fetchall()
    return [name for (name,) in rows]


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


class _Answer(BaseModel):
    """What a sandbox agent answers a look with. An agent of a newer release may say more."""

    ready: bool
    why: str
    room: int | None
    machine_type: str
    commit: str
    disk_free_bytes: int
    disk_bytes: int
    # An agent from before this field says nothing of it, and one whose Docker does not answer says None.
    holds: list[str] | None = None


async def _look_at(server: Server, runs: Collection[str]) -> bool:
    """Asks one added server's agent how it is. One that does not answer, or whose answer lacks something, gets no new
    run until it does. Returns whether it may take a run now that it could not before (_answered)."""
    try:
        async with asyncio.timeout(ANSWER_WITHIN), clients.sandbox_agent(server, LOOKS) as agent:
            found = _Answer.model_validate(await agent.look(sorted(runs)))
    except TimeoutError:
        await asyncio.to_thread(_silent, server.name, "no answer in time")
    except ValidationError as err:
        wrong = ", ".join(str(one["loc"][0]) if one["loc"] else one["msg"] for one in err.errors())
        await asyncio.to_thread(_silent, server.name, f"its answer has no usable {wrong}")
    except errors.MuxxyError as err:
        await asyncio.to_thread(_silent, server.name, str(err))
    else:
        return await asyncio.to_thread(_answered, server.name, found)
    return False


def _silent(name: str, err: str) -> None:
    """Keeps that a look failed. What the server said of itself last stays in its row until it answers again or is lost,
    since one failed look shows a person nothing and makes nothing it said untrue (shown). Once every look has failed for
    a minute it is told, once: the words kept then say that it was. A minute with no look at all, as while the scheduler
    was down, says nothing of the server, so the count starts again after one. A server that has never answered is not
    told: it may still be starting. Neither is one that is to be removed and holds no run: a deploy deletes it."""
    with db.session(autocommit=True) as conn, conn.transaction():
        row = conn.execute("SELECT why FROM scheduler.server WHERE name = %s FOR UPDATE", (name,)).fetchone()
        now = conn.execute(
            "UPDATE scheduler.server SET ready = false, silent_at = now(), silent_since = "
            "CASE WHEN silent_at > now() - interval '1 minute' THEN silent_since ELSE now() END "
            f"WHERE name = %s RETURNING {_LOST}, "
            f"answered_at IS NOT NULL AND (emptying_at IS NULL OR ({_PLACES_HELD}) > 0)",
            (name,),
        ).fetchone()
        if row is None or now is None:
            return
        is_lost, tells = now
        kept = row[0] if row[0] not in ("", LOST) else NO_ANSWER
        conn.execute("UPDATE scheduler.server SET why = %s WHERE name = %s", (LOST if is_lost else kept, name))
    if is_lost and tells and row[0] != LOST:
        log.error(
            "server %s has given no usable answer for a minute, so it gets no task sandboxes and its runs start again "
            "on another server: %s. Look at the server in Google Cloud, and start it again if it stopped",
            name,
            err.rstrip("."),
            extra={"problem": "outside"},
        )


def _answered(name: str, found: _Answer) -> bool:
    """Keeps what a server said of itself. One that a task sandbox did not start on lately stays out all the same.
    Returns whether it may take a run now that it could not before: it is ready again, has more room, or holds something
    no more that took a place."""
    told = said.capped(found.why)
    with db.session(autocommit=True) as conn, conn.transaction():
        row = conn.execute(
            "SELECT ready, why, coalesce(start_failed_at > now() - make_interval(mins => %s), false), "
            f"ready AND coalesce({_ANSWERS}, false), coalesce(room, 0), coalesce(holds, '{{}}') "
            "FROM scheduler.server WHERE name = %s FOR UPDATE",
            (KEPT_OUT_MINUTES, name),
        ).fetchone()
        if row is None:
            return False
        was_ready, before, kept_out, took, had_room, held = row
        ready = found.ready and not kept_out
        stays_out = (before if before.startswith(NOT_STARTED) else NOT_STARTED) if kept_out else ""
        conn.execute(
            "UPDATE scheduler.server SET ready = %s, why = %s, room = %s, commit = %s, "
            "machine_type = coalesce(nullif(%s, ''), machine_type), disk_free_bytes = %s, disk_bytes = %s, "
            "holds = %s, answered_at = now(), silent_since = NULL, silent_at = NULL, "
            "start_failed_at = CASE WHEN %s THEN start_failed_at END WHERE name = %s",
            (
                ready,
                told or stays_out,
                found.room,
                found.commit,
                found.machine_type,
                found.disk_free_bytes,
                found.disk_bytes,
                found.holds,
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
    return ready and (not took or (found.room or 0) > had_room or bool(set(held) - set(found.holds or ())))
