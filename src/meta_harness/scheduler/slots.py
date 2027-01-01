"""The slot each sandbox holds, and how many sandboxes the work wanted each minute.

A slot is a sandbox: the task policy's max_parallel is the most sandboxes alive at once (admission.py). A run asks
for its slot before its sandbox starts (`ask`) and gives it back once the sandbox is removed (`release`), through the
scheduler's `/v1/slots`. A task between its runs holds none.

A run of a task in flight asks from its workflow and waits (may_wait). Only an admission pass gives a waiting run its
slot (`give`), in the one order every slot is given in. The pass that starts a task gives its first run's slot with
it, kept under the task's id (`keep`) until that run asks. Every other ask is given at once, whatever the count: it
comes from the Lease step, whose sandbox starts then. So the count passes the limit only for a run that did not wait,
such as a check of the base branch.

A slot comes back in one of four ways: the release as the sandbox is removed, the workflow's own once the run is over
(run_service/slot_activities.py), the end of its task, and the most time a sandbox may be alive. Each admission pass
frees by the last two (`free_stale`), so a release that was lost, as after a worker that died, costs a slot for a
while only.

Each slot is on one server (servers.py): the main server, or one that holds only task sandboxes. The pass that gives a
slot says which. An ask that is given its slot at once, with none held before, gets the main server's. A run on an added
server that stopped answering gives its slot up as its workflow asks again, and is next in line for one on another. So
does one whose sandbox did not start on such a server (`give_up`), in the line from when it first asked.

The pass also records the minute's demand (`record_demand`), which holds until the next pass records another. Once a day
it deletes what is older than KEPT_DAYS (`delete_old`).

An ask, a slot given back or given up, and room a look finds on a server each send an event that wakes a pass (service.py).
What frees a slot with no event has a time in its row, and `next_due` says when the next of them comes.
"""

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, LiteralString, NamedTuple

import psycopg
from psycopg.rows import dict_row

from meta_harness import db, local_repos
from meta_harness.run_service.sandbox import CONTROL
from meta_harness.run_service.shared import is_run
from meta_harness.scheduler import servers

# How long a slot given back, and a minute's demand, are kept.
KEPT_DAYS = 90
# How long a slot stays kept for a started task whose first run has not asked for it. Its run asks within a minute or
# two: past this it is doing something else, or runs code that does not ask. A run that asks later waits its turn.
KEEP_MINUTES = 5
# How long past the most time a sandbox may be alive a slot may be held, for the time between a run's attempts, as
# while a deploy restarts the worker under it.
GRACE_MINUTES = 10
# Whether a slot is a deploy's smoke task's, which is left out of every count. Its repo is on its lock row
# (admission._running leaves it out the same way).
IS_SMOKE = (
    "EXISTS (SELECT 1 FROM scheduler.repo_area_lock l WHERE l.task_id = slot.task_id AND l.repo = %(smoke_repo)s)"
)
# Each queued task that waits for a free sandbox and nothing else (holds.py, `system_parallel`), and since when. The pass
# that starts one keeps its first run's slot at once and drops the hold only at its end, so a task with a slot, or a run
# that asks for one, is left out: it waits in the queue no more.
QUEUED_FOR_ONE: LiteralString = (
    "SELECT hold.task_id, hold.since FROM scheduler.task_hold hold WHERE hold.kind = 'system_parallel' AND NOT EXISTS "
    "(SELECT 1 FROM scheduler.sandbox_slot slot WHERE slot.task_id = hold.task_id AND slot.released_at IS NULL)"
)
# Whether a slot's task is in flight: it holds a lock row from its start until its run ends.
IN_FLIGHT = "EXISTS (SELECT 1 FROM scheduler.repo_area_lock l WHERE l.task_id = slot.task_id)"


@dataclass(frozen=True)
class WaitingRun:
    """A run that asked for its sandbox's slot and does not have it yet."""

    run_id: str
    task_id: str
    # The Temporal workflow to tell once the slot is given.
    workflow_id: str | None = None
    # Whether it is of a deploy's smoke task, which always gets a slot and counts toward no limit.
    smoke: bool = False
    # The server its sandbox was on when that server stopped answering. None for a run that starts its first.
    was_on: str | None = None
    # The added servers its sandbox did not start on.
    not_on: list[str] = field(default_factory=list)
    # Since when it waits. Two reads of one run are the same run, whenever it asked.
    asked_at: datetime | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Held:
    """A slot held now: its run, its task when it has one, the name of its server, and since when."""

    run_id: str
    task_id: str | None
    server: str
    given_at: datetime


@dataclass(frozen=True)
class Standing:
    """The slots as one pass finds them: how many each task holds (None: the sandboxes of no task), the runs that wait
    for one: first those whose server stopped, then the longest-waiting, and the runs that hold one on each server, by
    its name. A smoke task's slots are left out of held and on."""

    held: dict[str | None, int]
    waiting: list[WaitingRun]
    on: dict[str, set[str]]


class Released(NamedTuple):
    """What a release did. had_slot: whether the run had a slot, given back now or before. ended: whether this release
    ended something: a slot the run held, or its wait for one. server: where the slot was, None for a run that only
    waited."""

    had_slot: bool
    ended: bool
    server: str | None


class InUse(NamedTuple):
    """The task sandboxes as a page shows them (costs/vm_use.py, costs/server_use.py), for a pass to see whether they
    changed: each run that holds a slot, with its server, what waits for one, how many tasks are in flight, and the most
    sandboxes at once. A smoke task's are left out."""

    held: frozenset[tuple[str, str]]
    waiting: frozenset[str]
    in_flight: int
    slots: int | None


def ask(
    run_id: str,
    task_id: str | None = None,
    workflow_id: str | None = None,
    sandbox_limit_bytes: int | None = None,
    may_wait: bool = False,
) -> dict[str, Any]:
    """A run asks for its sandbox's slot. Returns the slot's row, whose given_at is None while the run has to wait.
    A run that gave its slot back and starts another sandbox, as a base check tried again does, holds it anew.

    may_wait: the run's workflow asks, and waits until a pass gives the slot. It takes over the slot kept for its
    task's first run when that is still there. A task the scheduler did not start has nothing to wait for, so its
    run, like every ask that cannot wait, is given its slot at once. An ask that cannot wait is the Lease step's, as a
    sandbox starts or a run tried again goes on in its own. So it sets given_at anew on a slot held already: given_at
    says when the sandbox last started, and free_stale counts from it.

    A run that may wait and holds a slot on a server that stopped answering (servers.lost) gives it up here, and waits
    for one on another. It is next in line (standing). An ask that cannot wait never moves a run: its step may only have
    restarted. The row says moved_from, the server a run that waited for such a slot was on, once it is given at once, and
    changed, whether the ask changed who holds a slot or waits for one. One asked again while the run waits does not."""
    with db.session(autocommit=True) as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "INSERT INTO scheduler.sandbox_slot AS slot (run_id, task_id, workflow_id, sandbox_limit_bytes, asked_at) "
            "VALUES (%s, %s, %s, %s, now()) ON CONFLICT (run_id) DO UPDATE SET task_id = EXCLUDED.task_id, "
            "workflow_id = EXCLUDED.workflow_id, sandbox_limit_bytes = EXCLUDED.sandbox_limit_bytes, "
            "asked_at = EXCLUDED.asked_at, given_at = NULL, released_at = NULL, server = NULL, not_on = '{}' "
            "WHERE slot.released_at IS NOT NULL",
            (run_id, task_id, workflow_id, sandbox_limit_bytes),
        )
        changed = cur.rowcount > 0
        # The workflow asks before it knows the sandbox's memory limit, which the Lease step then names.
        cur.execute(
            "UPDATE scheduler.sandbox_slot SET sandbox_limit_bytes = %s "
            "WHERE run_id = %s AND sandbox_limit_bytes IS NULL",
            (sandbox_limit_bytes, run_id),
        )
        gone = servers.lost(conn) if may_wait else []
        cur.execute(
            "UPDATE scheduler.sandbox_slot SET given_at = NULL, asked_at = now() "
            "WHERE run_id = %s AND given_at IS NOT NULL AND server = ANY(%s)",
            (run_id, gone),
        )
        changed = changed or cur.rowcount > 0
        cur.execute(
            f"SELECT given_at, server, {IN_FLIGHT} AS in_flight FROM scheduler.sandbox_slot slot WHERE run_id = %s",
            (run_id,),
        )
        found = cur.fetchone()
        assert found is not None, "the row was written in this transaction"
        moved_from = found["server"] if found["given_at"] is None else None
        if not (may_wait and found["in_flight"] and found["given_at"] is None):
            if _give(conn, run_id):
                changed = True
            elif not may_wait:
                cur.execute("UPDATE scheduler.sandbox_slot SET given_at = now() WHERE run_id = %s", (run_id,))
        elif kept := _take_kept(conn, str(task_id)):
            changed = True
            if kept not in gone:
                _give(conn, run_id, kept)
        cur.execute("SELECT * FROM scheduler.sandbox_slot WHERE run_id = %s", (run_id,))
        row = cur.fetchone()
    assert row is not None, "the row was written in this transaction"
    return {**row, "moved_from": moved_from if row["given_at"] else None, "changed": changed}


def _give(conn: psycopg.Connection, run_id: str, server: str = CONTROL) -> bool:
    """Gives the run the slot it asked for, on this server. True when it still waited for it, and the server is not one a
    deploy is to remove. That is read here again: it may have been asked for since the server was picked, and a run there
    would start again elsewhere."""
    given = conn.execute(
        "UPDATE scheduler.sandbox_slot SET given_at = now(), server = nullif(%(server)s, %(control)s) "
        "WHERE run_id = %(run_id)s AND given_at IS NULL AND released_at IS NULL AND NOT EXISTS "
        "(SELECT 1 FROM scheduler.server WHERE name = %(server)s AND emptying_at IS NOT NULL)",
        {"server": server, "control": CONTROL, "run_id": run_id},
    )
    return given.rowcount > 0


def give(run_id: str, server: str = CONTROL) -> bool:
    """An admission pass gives a waiting run its slot, on this server. False when it waits for none any more, or when the
    server is to be removed: the run then goes on waiting (_give)."""
    with db.session(autocommit=True) as conn:
        return _give(conn, run_id, server)


def give_up(run_id: str, why: str, servers_fault: bool) -> str | None:
    """The run's sandbox did not start on the added server its slot is on. The run waits for a slot on another, from
    when it first asked. servers_fault: the cause is the server's own, which then gets no new run for a while
    (servers.start_failed). Returns that server, None for a run that holds no slot on one."""
    with db.session(autocommit=True) as conn, conn.transaction():
        row = conn.execute(
            "SELECT server FROM scheduler.sandbox_slot WHERE run_id = %s AND given_at IS NOT NULL "
            "AND released_at IS NULL AND server IS NOT NULL FOR UPDATE",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        servers.may_hold(conn, row[0], run_id)
        if servers_fault:
            servers.start_failed(conn, row[0], why)
        conn.execute(
            "UPDATE scheduler.sandbox_slot SET given_at = NULL, server = NULL, not_on = array_append(not_on, %s) "
            "WHERE run_id = %s",
            (row[0], run_id),
        )
    return row[0]


def keep(task_id: str, server: str = CONTROL) -> None:
    """Gives a task that starts its first run's slot, on this server, kept until that run asks, since its id is not
    known yet. The row's run_id is the task's own id, which no run has (run_service.shared.run_id_for adds the run's
    number)."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO scheduler.sandbox_slot (run_id, task_id, asked_at, given_at, server) "
            "VALUES (%s, %s, now(), now(), nullif(%s, %s)) ON CONFLICT (run_id) DO NOTHING",
            (task_id, task_id, server, CONTROL),
        )


def drop_kept(task_id: str) -> None:
    """Frees the slot kept for a task's first run, as when the task did not start after all."""
    with db.session(autocommit=True) as conn:
        _take_kept(conn, task_id)


def _take_kept(conn: psycopg.Connection, task_id: str) -> str | None:
    """Removes the slot kept for the task's first run. Returns the server it was on, and None when there was none: of
    two runs that ask at once, one gets it. No sandbox had it yet, so no row of it stays."""
    kept = conn.execute(
        "DELETE FROM scheduler.sandbox_slot WHERE run_id = %s AND task_id = run_id RETURNING coalesce(server, %s)",
        (task_id, CONTROL),
    ).fetchone()
    return kept[0] if kept else None


def release(run_id: str, sandbox_peak_bytes: int | None = None, database_peak_bytes: int | None = None) -> Released:
    """Gives a run's slot back, with the most memory its sandbox and its database used. A run whose sandbox never
    started, or was started by a worker from before slots, had none. The first time it was given back is kept, and so is
    the larger peak, so a second release changes nothing, and one that comes after a pass freed the slot still adds the
    peaks. A run that still waits for its slot no longer asks for one."""
    with db.session(autocommit=True) as conn, conn.transaction():
        waited = conn.execute("DELETE FROM scheduler.sandbox_slot WHERE run_id = %s AND given_at IS NULL", (run_id,))
        given_back = conn.execute(
            "UPDATE scheduler.sandbox_slot SET released_at = COALESCE(released_at, now()), "
            "sandbox_peak_bytes = GREATEST(sandbox_peak_bytes, %s), "
            "database_peak_bytes = GREATEST(database_peak_bytes, %s) WHERE run_id = %s "
            "RETURNING server, released_at = now()",
            (sandbox_peak_bytes, database_peak_bytes, run_id),
        ).fetchone()
        if given_back and given_back[1]:
            servers.may_hold(conn, given_back[0], run_id)
    if given_back is None:
        return Released(False, waited.rowcount > 0, None)
    return Released(True, given_back[1], given_back[0] or CONTROL)


def standing() -> Standing:
    """The slots held and the runs that wait for one, for a pass to give the free ones by."""
    names = {"smoke_repo": _smoke_repo(), "control": CONTROL}
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT task_id, coalesce(server, %(control)s), array_agg(run_id) FROM scheduler.sandbox_slot slot "
            f"WHERE slot.given_at IS NOT NULL AND slot.released_at IS NULL AND NOT {IS_SMOKE} GROUP BY 1, 2",
            names,
        ).fetchall()
        waiting = waiting_runs(conn)
    held: dict[str | None, int] = {}
    on: dict[str, set[str]] = {}
    for task_id, server, runs in rows:
        held[task_id] = held.get(task_id, 0) + len(runs)
        on.setdefault(server, set()).update(runs)
    return Standing(held, waiting, on)


def waiting_runs(conn: psycopg.Connection) -> list[WaitingRun]:
    """The runs that asked for a slot and have none, a deploy's smoke task's among them: first those whose server
    stopped, then the longest-waiting."""
    rows = conn.execute(
        f"SELECT run_id, task_id, workflow_id, {IS_SMOKE}, server, not_on, asked_at FROM scheduler.sandbox_slot slot "
        "WHERE slot.given_at IS NULL AND slot.released_at IS NULL ORDER BY server IS NULL, asked_at, run_id",
        {"smoke_repo": _smoke_repo()},
    ).fetchall()
    return [WaitingRun(*row) for row in rows]


def placed() -> dict[str, list[str]]:
    """The runs that hold a slot on each added server, by its name: what may be there, which a look tells its agent. One
    that waits for a slot on another is not among them, so what it left there is removed.

    An agent refuses the whole look for one id that is no run's (shared.is_run), so no other id is told: a slot kept for
    a first run is under its task's id, and has nothing there yet. A base check's sandbox and a smoke task's are on the
    main server."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT server, array_agg(run_id) FROM scheduler.sandbox_slot "
            "WHERE server IS NOT NULL AND given_at IS NOT NULL AND released_at IS NULL GROUP BY server"
        ).fetchall()
    return {server: [run_id for run_id in runs if is_run(run_id)] for server, runs in rows}


def held(conn: psycopg.Connection) -> int:
    """How many slots are held now, a deploy's smoke task's left out."""
    return _count(conn, "slot.given_at IS NOT NULL")


def waiting(conn: psycopg.Connection) -> int:
    """How many runs wait for a slot now, a deploy's smoke task's left out."""
    return _count(conn, "slot.given_at IS NULL")


def waits(conn: psycopg.Connection) -> tuple[int, datetime | None]:
    """What waits for a free sandbox and nothing else, with when the longest of those waits began, None when nothing
    waits: each run that asked for a slot and has none, and each queued task held for the limit alone (QUEUED_FOR_ONE).
    A deploy's smoke task's are left out. Every page that says how full the VM is reads this."""
    row = conn.execute(
        "SELECT count(*), min(since) FROM ("
        "SELECT slot.asked_at AS since FROM scheduler.sandbox_slot slot WHERE slot.given_at IS NULL "
        f"AND slot.released_at IS NULL AND NOT {IS_SMOKE} "
        f"UNION ALL SELECT since FROM ({QUEUED_FOR_ONE}) AS queued) AS waits",
        {"smoke_repo": _smoke_repo()},
    ).fetchone()
    return (int(row[0]), row[1]) if row else (0, None)


def queued_for_one(conn: psycopg.Connection) -> dict[str, datetime]:
    """Each queued task that waits for a free sandbox and nothing else, with since when: the second half of `waits`."""
    return dict(conn.execute(QUEUED_FOR_ONE).fetchall())


def in_use_now(conn: psycopg.Connection, in_flight: int, limit: int | None) -> InUse:
    """Who holds a slot and who waits for one now (InUse), with these tasks in flight and this most at once."""
    runs = (run.run_id for run in waiting_runs(conn) if not run.smoke)
    held_now = frozenset((slot.run_id, slot.server) for slot in in_use(conn))
    return InUse(held_now, frozenset((*runs, *queued_for_one(conn))), in_flight, limit)


def _count(conn: psycopg.Connection, which: LiteralString) -> int:
    row = conn.execute(
        f"SELECT count(*) FROM scheduler.sandbox_slot slot WHERE {which} "
        f"AND slot.released_at IS NULL AND NOT {IS_SMOKE}",
        {"smoke_repo": _smoke_repo()},
    ).fetchone()
    return int(row[0]) if row else 0


def in_use(conn: psycopg.Connection) -> list[Held]:
    """Each slot held now, a deploy's smoke task's left out, the longest held first. A slot kept for a task's first run
    is listed under the task's id."""
    rows = conn.execute(
        "SELECT slot.run_id, slot.task_id, coalesce(slot.server, %(control)s), slot.given_at "
        "FROM scheduler.sandbox_slot slot "
        f"WHERE slot.given_at IS NOT NULL AND slot.released_at IS NULL AND NOT {IS_SMOKE} "
        "ORDER BY slot.given_at, slot.run_id",
        {"smoke_repo": _smoke_repo(), "control": CONTROL},
    ).fetchall()
    return [Held(*row) for row in rows]


def alive(conn: psycopg.Connection) -> list[tuple[str, str | None, str]]:
    """The sandboxes a deploy waits for before it stops the main server (in_use): each one's run, its task when it has
    one, and the name of its server. A slot kept for a task's first run is among them until a pass in the drain frees it
    (free_stale)."""
    return [(slot.run_id, slot.task_id, slot.server) for slot in in_use(conn)]


def _smoke_repo() -> str:
    """The smoke repo as a lock row names it."""
    return str(local_repos.smoke_repo()).lower()


def free_stale(moved_on: Collection[str] = (), stopping: bool = False, pending: Collection[str] = ()) -> int:
    """Frees each slot whose sandbox must be gone, with no peaks, and returns how many: a task's once the task is no
    longer in flight (it holds no lock row), and any slot once its sandbox last started longer ago than a sandbox may
    be alive (_longest_alive). The second is for a slot whose release was lost while its task goes on, as at its pull
    request.

    What never had a sandbox leaves no row: a run's ask once its task is no longer in flight, and a slot kept for a
    first run that is not about to start. That is one of a task no longer in flight or that waits on something else
    (moved_on), one older than KEEP_MINUTES, and every one while a drain or the kill switch lets no sandbox start
    (stopping): that run then asks, and waits like any other. A repair with an unknown dispatch outcome keeps
    its reservation until the scheduler has checked Temporal."""
    with db.session(autocommit=True) as conn:
        freed = conn.execute(
            "DELETE FROM scheduler.sandbox_slot slot WHERE slot.released_at IS NULL AND slot.task_id IS NOT NULL "
            f"AND (slot.given_at IS NULL OR slot.run_id = slot.task_id) AND NOT {IN_FLIGHT} "
            "AND task_id <> ALL(%s)",
            (list(pending),),
        ).rowcount
        freed += conn.execute(
            "DELETE FROM scheduler.sandbox_slot WHERE run_id = task_id AND task_id <> ALL(%s) "
            "AND (%s OR task_id = ANY(%s) OR given_at < now() - make_interval(mins => %s))",
            (list(pending), stopping, list(moved_on), KEEP_MINUTES),
        ).rowcount
        freed += conn.execute(
            "UPDATE scheduler.sandbox_slot slot SET released_at = now() WHERE slot.released_at IS NULL "
            f"AND slot.task_id IS NOT NULL AND NOT {IN_FLIGHT} AND task_id <> ALL(%s)",
            (list(pending),),
        ).rowcount
        past = "released_at IS NULL AND given_at < now() - %s"
        grace = timedelta(minutes=GRACE_MINUTES)
        # The harness profiles are read only while a slot is held past the grace: every bound is longer.
        if conn.execute(f"SELECT 1 FROM scheduler.sandbox_slot WHERE {past} LIMIT 1", (grace,)).fetchone():
            freed += conn.execute(
                f"UPDATE scheduler.sandbox_slot SET released_at = now() WHERE {past} "
                "AND (task_id IS NULL OR task_id <> ALL(%s))",
                (_longest_alive() + grace, list(pending)),
            ).rowcount
    return freed


def next_due(pending: Collection[str] = ()) -> datetime | None:
    """When a pass next frees a slot by its time alone (free_stale): a slot kept for a first run that did not ask, or one
    whose sandbox started longer ago than a sandbox may be alive. None while no slot is held. pending: the repairs whose
    start is not confirmed, which keep theirs."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT min(given_at) FILTER (WHERE run_id = task_id), min(given_at) FROM scheduler.sandbox_slot "
            "WHERE released_at IS NULL AND given_at IS NOT NULL AND (task_id IS NULL OR task_id <> ALL(%s))",
            (list(pending),),
        ).fetchone()
    kept, held_since = row or (None, None)
    found = [kept + timedelta(minutes=KEEP_MINUTES)] if kept else []
    if held_since:
        found.append(held_since + _longest_alive() + timedelta(minutes=GRACE_MINUTES))
    return min(found, default=None)


def _longest_alive() -> timedelta:
    """The most time a sandbox may be alive after it starts: one attempt of a run on the harness profile that gives it
    the most, or a check of the base branch, whose sandbox takes a slot too (run_service/base_checks.py)."""
    from meta_harness.run_service import routing, workflows

    runs = (workflows.run_timeout(profile) for profile in routing.profiles().values())
    return max(workflows.BASE_CHECKS_TIMEOUT, *runs)


def record_demand(conn: psycopg.Connection, queued: int, in_flight: int, limit: int | None) -> bool:
    """Records the minute's demand as one pass found it, each figure the larger of this pass's and the minute's so
    far. queued: the queued tasks that wait for a slot and nothing else, counted as waiting with the runs that wait
    for one. limit: the most sandboxes at once. True when this pass began the minute.

    A pass runs only when something changed, so what it found last holds until the next one (last_alive, last_waiting).
    A minute that begins later therefore starts from what the row before it left."""
    alive, waits_now = held(conn), waiting(conn) + queued
    found = {"alive": alive, "waiting": waits_now, "in_flight": in_flight, "slots": limit}
    began = conn.execute(
        "INSERT INTO scheduler.demand_minute "
        "(minute, alive, waiting, in_flight, slots, by_sandbox, last_alive, last_waiting) "
        "SELECT date_trunc('minute', now()), GREATEST(%(alive)s, before.last_alive), "
        "GREATEST(%(waiting)s, before.last_waiting), %(in_flight)s, %(slots)s, true, %(alive)s, %(waiting)s "
        "FROM (SELECT 1) AS one LEFT JOIN (SELECT last_alive, last_waiting FROM scheduler.demand_minute "
        "WHERE minute < date_trunc('minute', now()) ORDER BY minute DESC LIMIT 1) AS before ON true "
        "ON CONFLICT (minute) DO NOTHING",
        found,
    ).rowcount
    if not began:
        conn.execute(
            "UPDATE scheduler.demand_minute SET alive = GREATEST(alive, %(alive)s), "
            "waiting = GREATEST(waiting, %(waiting)s), in_flight = GREATEST(in_flight, %(in_flight)s), "
            "slots = GREATEST(slots, %(slots)s), by_sandbox = true, last_alive = %(alive)s, last_waiting = %(waiting)s "
            "WHERE minute = date_trunc('minute', now())",
            found,
        )
    return bool(began)


def delete_old() -> None:
    """Deletes each minute's demand, and each slot given back, from more than KEPT_DAYS ago. The newest minute stays,
    since it says how the demand stands now."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "DELETE FROM scheduler.demand_minute WHERE minute < now() - make_interval(days => %s) "
            "AND minute < (SELECT max(minute) FROM scheduler.demand_minute)",
            (KEPT_DAYS,),
        )
        conn.execute(
            "DELETE FROM scheduler.sandbox_slot WHERE released_at < now() - make_interval(days => %s)", (KEPT_DAYS,)
        )


# Each minute from start until end that has a demand, up to the one now: the minutes recorded, and those after each, which
# wanted what the last pass before them left.
_MINUTES: LiteralString = (
    "WITH kept AS (SELECT *, lead(minute) OVER (ORDER BY minute) AS next FROM scheduler.demand_minute "
    "WHERE minute < %(end)s AND minute >= coalesce("
    "(SELECT max(minute) FROM scheduler.demand_minute WHERE minute < %(start)s), %(start)s)), "
    "minutes AS (SELECT minute, alive, waiting, slots, by_sandbox FROM kept WHERE minute >= %(start)s "
    "UNION ALL SELECT later, last_alive, last_waiting, slots, true FROM kept, generate_series("
    "greatest(minute + interval '1 minute', %(start)s), "
    "least(coalesce(next, %(end)s) - interval '1 minute', date_trunc('minute', now())), interval '1 minute') AS later "
    "WHERE last_alive IS NOT NULL) "
)


def demand_by_day(conn: psycopg.Connection, start: datetime, end: datetime) -> list[tuple[Any, ...]]:
    """Each UTC day's demand from start until end, for the days with a record: the day, whether any minute counted
    sandboxes, the most slots, how many minutes had work waiting, and, for each minute that wanted a sandbox, the minute
    (since the epoch), the sandboxes alive and the work waiting, as three lists in order. A day in which nothing changed
    has the demand that held through it (_MINUTES)."""
    wanted = "FILTER (WHERE by_sandbox AND alive + waiting > 0)"
    return conn.execute(
        _MINUTES + "SELECT (minute AT TIME ZONE 'UTC')::date, bool_or(by_sandbox), max(slots), "
        "count(*) FILTER (WHERE by_sandbox AND waiting > 0), "
        f"array_agg((extract(epoch FROM minute) / 60)::integer ORDER BY minute) {wanted}, "
        f"array_agg(alive ORDER BY minute) {wanted}, array_agg(waiting ORDER BY minute) {wanted} "
        "FROM minutes GROUP BY 1",
        {"start": start, "end": end},
    ).fetchall()


def demand_since(conn: psycopg.Connection) -> datetime | None:
    """Since which minute the demand has been what it is now, None while nothing is wanted. A level of demand counts only
    after some minutes in a row (costs/sizing.py), and no event says that they have passed."""
    row = conn.execute(
        "WITH newest AS (SELECT last_alive + last_waiting AS wanted FROM scheduler.demand_minute "
        "ORDER BY minute DESC LIMIT 1) "
        "SELECT coalesce((SELECT max(minute) + interval '1 minute' FROM scheduler.demand_minute "
        "WHERE alive + waiting <> wanted OR last_alive + last_waiting IS DISTINCT FROM wanted), "
        "(SELECT min(minute) FROM scheduler.demand_minute)) FROM newest WHERE wanted > 0"
    ).fetchone()
    return row[0] if row else None


def memory_used(conn: psycopg.Connection, since: datetime) -> tuple[int, int | None, int] | None:
    """Of the runs that asked for a slot since then and have their memory recorded: how many, the most one used (its
    sandbox's peak and its database's), and how many sandboxes' peak reached their own limit."""
    return conn.execute(
        "SELECT count(*), max(sandbox_peak_bytes + coalesce(database_peak_bytes, 0)), "
        "count(*) FILTER (WHERE sandbox_peak_bytes >= sandbox_limit_bytes) "
        "FROM scheduler.sandbox_slot WHERE sandbox_peak_bytes IS NOT NULL AND asked_at >= %s",
        (since,),
    ).fetchone()
