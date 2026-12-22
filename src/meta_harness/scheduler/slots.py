"""The slot each sandbox holds, and how many sandboxes the work wanted each minute.

A run asks for a slot before its sandbox starts (`ask`) and gives it back once the sandbox is removed (`release`),
through the scheduler's `/v1/slots`. This is a record only: every ask is given at once, and no run waits for its
answer. How many tasks run at once is still decided by the tasks in flight (admission.py).

Each admission pass frees the slots whose sandbox must be gone (`free_stale`), as after a worker that died, and
records the minute's demand (`record_demand`). Once a day it deletes what is older than KEPT_DAYS (`delete_old`).
"""

from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import db, local_repos

# How long a slot given back, and a minute's demand, are kept.
KEPT_DAYS = 90
# How long past the longest run a sandbox of no task may hold its slot: the bound a deploy's drain waits
# (.github/workflows/deploy.yml).
GRACE_MINUTES = 10


def ask(
    run_id: str,
    task_id: str | None = None,
    workflow_id: str | None = None,
    sandbox_limit_bytes: int | None = None,
) -> dict[str, Any]:
    """Records that a run asks for its sandbox's slot, and returns the slot's row. A run that holds its slot already
    asks again when its activity is tried again: that changes nothing. A run that gave its slot back and starts
    another sandbox, as a base check tried again does, holds it anew."""
    with db.session(autocommit=True) as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "INSERT INTO scheduler.sandbox_slot AS slot (run_id, task_id, workflow_id, sandbox_limit_bytes, asked_at) "
            "VALUES (%s, %s, %s, %s, now()) ON CONFLICT (run_id) DO UPDATE SET task_id = EXCLUDED.task_id, "
            "workflow_id = EXCLUDED.workflow_id, sandbox_limit_bytes = EXCLUDED.sandbox_limit_bytes, "
            "asked_at = EXCLUDED.asked_at, given_at = NULL, released_at = NULL WHERE slot.released_at IS NOT NULL",
            (run_id, task_id, workflow_id, sandbox_limit_bytes),
        )
        _give(conn, run_id)
        cur.execute("SELECT * FROM scheduler.sandbox_slot WHERE run_id = %s", (run_id,))
        row = cur.fetchone()
    assert row is not None, "the row was written in this transaction"
    return row


def _give(conn: psycopg.Connection, run_id: str) -> None:
    """Decides whether the run gets the slot it asked for. Every ask is given at once."""
    conn.execute(
        "UPDATE scheduler.sandbox_slot SET given_at = asked_at WHERE run_id = %s AND given_at IS NULL", (run_id,)
    )


def release(run_id: str, sandbox_peak_bytes: int | None = None, database_peak_bytes: int | None = None) -> bool:
    """Gives a run's slot back, with the most memory its sandbox and its database used. True when the run had a slot:
    a run whose sandbox never started, or was started by a worker from before slots, has none. The first time it was
    given back is kept, and so is the larger peak, so a second release changes nothing, and one that comes after a
    pass freed the slot still adds the peaks."""
    with db.session(autocommit=True) as conn:
        given_back = conn.execute(
            "UPDATE scheduler.sandbox_slot SET released_at = COALESCE(released_at, now()), "
            "sandbox_peak_bytes = GREATEST(sandbox_peak_bytes, %s), "
            "database_peak_bytes = GREATEST(database_peak_bytes, %s) WHERE run_id = %s",
            (sandbox_peak_bytes, database_peak_bytes, run_id),
        )
    return given_back.rowcount > 0


def held(conn: psycopg.Connection) -> int:
    """How many slots are held now, a deploy's smoke task's left out. Its repo is on its lock row
    (admission._running leaves it out the same way)."""
    row = conn.execute(
        "SELECT count(*) FROM scheduler.sandbox_slot slot WHERE slot.given_at IS NOT NULL "
        "AND slot.released_at IS NULL AND NOT EXISTS (SELECT 1 FROM scheduler.repo_area_lock l "
        "WHERE l.task_id = slot.task_id AND l.repo = %s)",
        (str(local_repos.smoke_repo()).lower(),),
    ).fetchone()
    return int(row[0]) if row else 0


def free_stale() -> int:
    """Frees each slot whose sandbox must be gone, with no peaks, and returns how many: a task's once the task is no
    longer in flight (it holds no lock row), and one of no task once it is older than the longest run may take."""
    with db.session(autocommit=True) as conn:
        freed = conn.execute(
            "UPDATE scheduler.sandbox_slot slot SET released_at = now() WHERE slot.released_at IS NULL "
            "AND slot.task_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM scheduler.repo_area_lock l "
            "WHERE l.task_id = slot.task_id)"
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


def record_demand(conn: psycopg.Connection, waiting: int, in_flight: int, limit: int | None) -> bool:
    """Records the minute's demand as one pass found it, each figure the larger of this pass's and the minute's so
    far. waiting: the queued tasks that wait for a slot and nothing else. limit: the most that run at once. True when
    this pass began the minute."""
    found = (held(conn), waiting, in_flight, limit)
    began = conn.execute(
        "INSERT INTO scheduler.demand_minute (minute, alive, waiting, in_flight, slots) "
        "VALUES (date_trunc('minute', now()), %s, %s, %s, %s) ON CONFLICT (minute) DO NOTHING",
        found,
    ).rowcount
    if not began:
        conn.execute(
            "UPDATE scheduler.demand_minute SET alive = GREATEST(alive, %s), waiting = GREATEST(waiting, %s), "
            "in_flight = GREATEST(in_flight, %s), slots = GREATEST(slots, %s) "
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
