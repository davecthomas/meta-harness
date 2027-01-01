"""What other packages ask of this package's tables: each function runs one statement on the caller's connection, and each piece is one table's columns for a join. It imports no Muxxy code (tests/test_table_owners.py)."""

from datetime import datetime
from decimal import Decimal
from typing import Any, LiteralString

import psycopg
from psycopg.rows import TupleRow, dict_row


def spent_by_task(conn: psycopg.Connection, task_ids: list[str]) -> list[tuple[str, Decimal]]:
    """What each of these tasks has spent on its runs, in dollars, by its id. A task with no run is left out."""
    return conn.execute(
        "SELECT task_id, COALESCE(sum(spent_usd), 0) FROM run_service.run WHERE task_id = ANY(%s) GROUP BY task_id",
        (task_ids,),
    ).fetchall()


# What a stop reads of a run. end_reason: a run that an error ended has no reason of its own, and keeps that error's
# type.
_FOR_STOP: LiteralString = (
    "id, attempt_no, route_tier, model, turns, spent_usd, base_sha, limits, started_at, stopped_at, ended_at, "
    "coalesce(end_reason, ended_on) AS end_reason"
)


def ended_since(conn: psycopg.Connection, task_id: str, since: datetime | None) -> list[dict[str, Any]]:
    """What a stop reads of each run of the task that ended since (None: of all of them), the last to end first."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {_FOR_STOP} FROM run_service.run WHERE task_id = %s AND ended_at >= coalesce(%s, ended_at) "
            "ORDER BY ended_at DESC, attempt_no DESC",
            (task_id, since),
        )
        return cur.fetchall()


def named(conn: psycopg.Connection, run_ids: list[str]) -> list[dict[str, Any]]:
    """What a stop reads of each of these runs."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(f"SELECT {_FOR_STOP} FROM run_service.run WHERE id = ANY(%s)", (run_ids,)).fetchall()


def of_tasks(conn: psycopg.Connection, task_ids: list[str]) -> list[TupleRow]:
    """Each run of these tasks, the first to end first: its task, its id, when it ended, the turns it finished, why it
    ended, its tier and what it cost."""
    return conn.execute(
        "SELECT task_id, id, ended_at, turns, coalesce(end_reason, ended_on), route_tier, spent_usd FROM run_service.run "
        "WHERE task_id = ANY(%s) ORDER BY ended_at",
        (task_ids,),
    ).fetchall()


def tasks_that_ran(conn: psycopg.Connection, models: list[str]) -> list[TupleRow]:
    """Each task with a run on one of these models, each <engine>:<model>, and that model. A run is recorded when it
    ends, so a task whose first run is still going is not among them. The planner tells the people whose work ran on
    a model a sysadmin replaced (planner/model_swaps.py)."""
    return conn.execute(
        "SELECT DISTINCT task_id, model FROM run_service.run WHERE model = ANY(%s)", (models,)
    ).fetchall()


# When each run of a task ended, for a join with the task's stops (stop_steps/stops.py).
RUNS_TO_JOIN: LiteralString = "SELECT task_id, ended_at FROM run_service.run"
