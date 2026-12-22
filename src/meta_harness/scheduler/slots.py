"""The slot each sandbox holds, and how many sandboxes the work wanted each minute.

A slot is a sandbox: the task policy's max_parallel is the most sandboxes alive at once (admission.py). A run asks
for its slot before its sandbox starts (`ask`) and gives it back once the sandbox is removed (`release`), through the
scheduler's `/v1/slots`. A task between its runs holds none.

A run of a task in flight asks from its workflow and waits (may_wait). Only an admission pass gives a waiting run its
slot (`give`), in the one order every slot is given in. The pass that starts a task gives its first run's slot with
it, kept under the task's id (`keep`) until that run asks. Every other ask is given at once, whatever the count: it
comes from the Lease step, whose sandbox starts then. So the count passes the limit only for a run that did not wait,
such as a check of the base branch.

Each admission pass frees the slots whose sandbox must be gone (`free_stale`), as after a worker that died, and
records the minute's demand (`record_demand`). Once a day it deletes what is older than KEPT_DAYS (`delete_old`).
"""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, LiteralString

import psycopg
from psycopg.rows import dict_row

from meta_harness import db, local_repos

# How long a slot given back, and a minute's demand, are kept.
KEPT_DAYS = 90
# How long a slot stays kept for a started task whose first run has not asked for it. Its run asks within a minute or
# two: past this it is doing something else, or runs code that does not ask. A run that asks later waits its turn.
KEEP_MINUTES = 5
# How long past the longest run a sandbox of no task may hold its slot: the bound a deploy's drain waits
# (.github/workflows/deploy.yml).
GRACE_MINUTES = 10
# Whether a slot is a deploy's smoke task's, which is left out of every count. Its repo is on its lock row
# (admission._running leaves it out the same way).
IS_SMOKE = (
    "EXISTS (SELECT 1 FROM scheduler.repo_area_lock l WHERE l.task_id = slot.task_id AND l.repo = %(smoke_repo)s)"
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


@dataclass(frozen=True)
class Standing:
    """The slots as one pass finds them: how many each task holds (None: the sandboxes of no task), and the runs that
    wait for one, the longest-waiting first. A smoke task's slots are left out of held."""

    held: dict[str | None, int]
    waiting: list[WaitingRun]


def ask(
    run_id: str,
    task_id: str | None = None,
    workflow_id: str | None = None,
    sandbox_limit_bytes: int | None = None,
    may_wait: bool = False,
) -> dict[str, Any]:
    """A run asks for its sandbox's slot. Returns the slot's row, whose given_at is None while the run has to wait.
    A run that holds its slot already asks again when its activity is tried again: that changes nothing. A run that
    gave its slot back and starts another sandbox, as a base check tried again does, holds it anew.

    may_wait: the run's workflow asks, and waits until a pass gives the slot. It takes over the slot kept for its
    task's first run when that is still there. A task the scheduler did not start has nothing to wait for, so its
    run, like every ask that cannot wait, is given its slot at once."""
    with db.session(autocommit=True) as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "INSERT INTO scheduler.sandbox_slot AS slot (run_id, task_id, workflow_id, sandbox_limit_bytes, asked_at) "
            "VALUES (%s, %s, %s, %s, now()) ON CONFLICT (run_id) DO UPDATE SET task_id = EXCLUDED.task_id, "
            "workflow_id = EXCLUDED.workflow_id, sandbox_limit_bytes = EXCLUDED.sandbox_limit_bytes, "
            "asked_at = EXCLUDED.asked_at, given_at = NULL, released_at = NULL WHERE slot.released_at IS NOT NULL",
            (run_id, task_id, workflow_id, sandbox_limit_bytes),
        )
        # The workflow asks before it knows the sandbox's memory limit, which the Lease step then names.
        cur.execute(
            "UPDATE scheduler.sandbox_slot SET sandbox_limit_bytes = %s "
            "WHERE run_id = %s AND sandbox_limit_bytes IS NULL",
            (sandbox_limit_bytes, run_id),
        )
        cur.execute(
            f"SELECT given_at, {IN_FLIGHT} AS in_flight FROM scheduler.sandbox_slot slot WHERE run_id = %s", (run_id,)
        )
        found = cur.fetchone()
        waits = may_wait and found is not None and found["in_flight"] and found["given_at"] is None
        if not waits or _take_kept(conn, str(task_id)):
            _give(conn, run_id)
        cur.execute("SELECT * FROM scheduler.sandbox_slot WHERE run_id = %s", (run_id,))
        row = cur.fetchone()
    assert row is not None, "the row was written in this transaction"
    return row


def _give(conn: psycopg.Connection, run_id: str) -> bool:
    """Gives the run the slot it asked for. True when it still waited for it."""
    given = conn.execute(
        "UPDATE scheduler.sandbox_slot SET given_at = now() "
        "WHERE run_id = %s AND given_at IS NULL AND released_at IS NULL",
        (run_id,),
    )
    return given.rowcount > 0


def give(run_id: str) -> bool:
    """An admission pass gives a waiting run its slot. True when it still waited for one."""
    with db.session(autocommit=True) as conn:
        return _give(conn, run_id)


def keep(task_id: str) -> None:
    """Gives a task that starts its first run's slot, kept until that run asks, since its id is not known yet. The
    row's run_id is the task's own id, which no run has (run_service.shared.run_id_for adds the run's number)."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO scheduler.sandbox_slot (run_id, task_id, asked_at, given_at) VALUES (%s, %s, now(), now()) "
            "ON CONFLICT (run_id) DO NOTHING",
            (task_id, task_id),
        )


def drop_kept(task_id: str) -> None:
    """Frees the slot kept for a task's first run, as when the task did not start after all."""
    with db.session(autocommit=True) as conn:
        _take_kept(conn, task_id)


def _take_kept(conn: psycopg.Connection, task_id: str) -> bool:
    """Removes the slot kept for the task's first run. True when there was one: of two runs that ask at once, one
    gets it. No sandbox had it yet, so no row of it stays."""
    kept = conn.execute("DELETE FROM scheduler.sandbox_slot WHERE run_id = %s AND task_id = run_id", (task_id,))
    return kept.rowcount > 0


def release(run_id: str, sandbox_peak_bytes: int | None = None, database_peak_bytes: int | None = None) -> bool:
    """Gives a run's slot back, with the most memory its sandbox and its database used. True when the run had a slot:
    a run whose sandbox never started, or was started by a worker from before slots, has none. The first time it was
    given back is kept, and so is the larger peak, so a second release changes nothing, and one that comes after a
    pass freed the slot still adds the peaks. A run that still waits for its slot no longer asks for one."""
    with db.session(autocommit=True) as conn, conn.transaction():
        conn.execute("DELETE FROM scheduler.sandbox_slot WHERE run_id = %s AND given_at IS NULL", (run_id,))
        given_back = conn.execute(
            "UPDATE scheduler.sandbox_slot SET released_at = COALESCE(released_at, now()), "
            "sandbox_peak_bytes = GREATEST(sandbox_peak_bytes, %s), "
            "database_peak_bytes = GREATEST(database_peak_bytes, %s) WHERE run_id = %s",
            (sandbox_peak_bytes, database_peak_bytes, run_id),
        )
    return given_back.rowcount > 0


def standing() -> Standing:
    """The slots held and the runs that wait for one, for a pass to give the free ones by."""
    smoke_repo = {"smoke_repo": _smoke_repo()}
    with db.session(autocommit=True) as conn:
        held = conn.execute(
            "SELECT task_id, count(*) FROM scheduler.sandbox_slot slot WHERE slot.given_at IS NOT NULL "
            f"AND slot.released_at IS NULL AND NOT {IS_SMOKE} GROUP BY task_id",
            smoke_repo,
        ).fetchall()
        waiting = conn.execute(
            f"SELECT run_id, task_id, workflow_id, {IS_SMOKE} FROM scheduler.sandbox_slot slot "
            "WHERE slot.given_at IS NULL AND slot.released_at IS NULL ORDER BY asked_at, run_id",
            smoke_repo,
        ).fetchall()
    return Standing({row[0]: int(row[1]) for row in held}, [WaitingRun(*row) for row in waiting])


def held(conn: psycopg.Connection) -> int:
    """How many slots are held now, a deploy's smoke task's left out."""
    return _count(conn, "slot.given_at IS NOT NULL")


def waiting(conn: psycopg.Connection) -> int:
    """How many runs wait for a slot now, a deploy's smoke task's left out."""
    return _count(conn, "slot.given_at IS NULL")


def _count(conn: psycopg.Connection, which: LiteralString) -> int:
    row = conn.execute(
        f"SELECT count(*) FROM scheduler.sandbox_slot slot WHERE {which} "
        f"AND slot.released_at IS NULL AND NOT {IS_SMOKE}",
        {"smoke_repo": _smoke_repo()},
    ).fetchone()
    return int(row[0]) if row else 0


def _smoke_repo() -> str:
    """The smoke repo as a lock row names it."""
    return str(local_repos.smoke_repo()).lower()


def free_stale(moved_on: Collection[str] = (), stopping: bool = False) -> int:
    """Frees each slot whose sandbox must be gone, with no peaks, and returns how many: a task's once the task is no
    longer in flight (it holds no lock row), and one of no task once it is older than the longest run may take.

    What never had a sandbox leaves no row: a run's ask once its task is no longer in flight, and a slot kept for a
    first run that is not about to start. That is one of a task no longer in flight or that waits on something else
    (moved_on), one older than KEEP_MINUTES, and every one while a drain or the kill switch lets no sandbox start
    (stopping): that run then asks, and waits like any other."""
    with db.session(autocommit=True) as conn:
        freed = conn.execute(
            "DELETE FROM scheduler.sandbox_slot slot WHERE slot.released_at IS NULL AND slot.task_id IS NOT NULL "
            f"AND (slot.given_at IS NULL OR slot.run_id = slot.task_id) AND NOT {IN_FLIGHT}"
        ).rowcount
        freed += conn.execute(
            "DELETE FROM scheduler.sandbox_slot WHERE run_id = task_id "
            "AND (%s OR task_id = ANY(%s) OR given_at < now() - make_interval(mins => %s))",
            (stopping, list(moved_on), KEEP_MINUTES),
        ).rowcount
        freed += conn.execute(
            "UPDATE scheduler.sandbox_slot slot SET released_at = now() WHERE slot.released_at IS NULL "
            f"AND slot.task_id IS NOT NULL AND NOT {IN_FLIGHT}"
        ).rowcount
        # The harness profiles are read only while such a slot is held.
        if conn.execute(
            "SELECT 1 FROM scheduler.sandbox_slot WHERE released_at IS NULL AND task_id IS NULL LIMIT 1"
        ).fetchone():
            freed += conn.execute(
                "UPDATE scheduler.sandbox_slot SET released_at = now() WHERE released_at IS NULL "
                "AND task_id IS NULL AND given_at < now() - make_interval(secs => %s)",
                (60 * (_longest_run_minutes() + GRACE_MINUTES),),
            ).rowcount
    return freed


def _longest_run_minutes() -> float:
    """The longest any harness profile lets a run take."""
    from meta_harness.run_service import routing

    return max(float(profile["max_minutes"]) for profile in routing.profiles().values())


def record_demand(conn: psycopg.Connection, queued: int, in_flight: int, limit: int | None) -> bool:
    """Records the minute's demand as one pass found it, each figure the larger of this pass's and the minute's so
    far. queued: the queued tasks that wait for a slot and nothing else, counted as waiting with the runs that wait
    for one. limit: the most sandboxes at once. True when this pass began the minute."""
    found = (held(conn), waiting(conn) + queued, in_flight, limit)
    began = conn.execute(
        "INSERT INTO scheduler.demand_minute (minute, alive, waiting, in_flight, slots, by_sandbox) "
        "VALUES (date_trunc('minute', now()), %s, %s, %s, %s, true) ON CONFLICT (minute) DO NOTHING",
        found,
    ).rowcount
    if not began:
        conn.execute(
            "UPDATE scheduler.demand_minute SET alive = GREATEST(alive, %s), waiting = GREATEST(waiting, %s), "
            "in_flight = GREATEST(in_flight, %s), slots = GREATEST(slots, %s), by_sandbox = true "
            "WHERE minute = date_trunc('minute', now())",
            found,
        )
    return bool(began)


def delete_old() -> None:
    """Deletes each minute's demand, and each slot given back, from more than KEPT_DAYS ago."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "DELETE FROM scheduler.demand_minute WHERE minute < now() - make_interval(days => %s)", (KEPT_DAYS,)
        )
        conn.execute(
            "DELETE FROM scheduler.sandbox_slot WHERE released_at < now() - make_interval(days => %s)", (KEPT_DAYS,)
        )
