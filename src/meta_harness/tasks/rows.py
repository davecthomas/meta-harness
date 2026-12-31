"""What other packages ask of this package's tables: each function runs one statement on the caller's connection, and each piece is one table's columns for a join. It imports no Muxxy code (tests/test_table_owners.py)."""

from typing import Any, LiteralString

import psycopg
from psycopg.rows import TupleRow, dict_row


def by_task() -> tuple[str, ...]:
    """The task service's tables whose rows follow their task's read rule."""
    return ("tasks.approval", "tasks.health_impact", "tasks.pushed", "tasks.task_message", "tasks.workflow_change")


def goal_and_caller(conn: psycopg.Connection, task_id: str) -> dict[str, Any] | None:
    """The goal a task belongs to, and the label of the key that made it."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT goal_id, caller FROM tasks.task WHERE id = %s", (task_id,))
        return cur.fetchone()


# What a stop reads of its task (stop_steps/stops.py).
_FOR_STOP: LiteralString = (
    "id, status, status_changed_at, status_reason, reason_kind, reason_facts, pr_url, resume, head_sha, pull_head, "
    "pull_work, words, stopped_by_switch, goal_ended, cancel_by, cancel_who, goal_id, repo"
)


def for_stop(conn: psycopg.Connection, task_id: str) -> dict[str, Any] | None:
    """What a stop reads of its task. None for no such task."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(f"SELECT {_FOR_STOP} FROM tasks.task WHERE id = %s", (task_id,)).fetchone()


def for_stops(conn: psycopg.Connection, task_ids: list[str]) -> list[dict[str, Any]]:
    """What a stop reads of its task, for each of these tasks."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {_FOR_STOP} FROM tasks.task WHERE id = ANY(%s)", (task_ids,))
        return cur.fetchall()


def for_stops_in(conn: psycopg.Connection, task_ids: list[str], statuses: list[str]) -> list[dict[str, Any]]:
    """`for_stops`, for those of these tasks that are in one of these statuses."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT {_FOR_STOP} FROM tasks.task WHERE id = ANY(%s) AND status = ANY(%s)",
            (task_ids, statuses),
        )
        return cur.fetchall()


def locked_status(conn: psycopg.Connection, task_id: str) -> TupleRow | None:
    """The task's status and since when it has it, its row locked until the caller's transaction ends. None for no such
    task."""
    return conn.execute(
        "SELECT status, status_changed_at FROM tasks.task WHERE id = %s FOR UPDATE", (task_id,)
    ).fetchone()


def pull_commits(conn: psycopg.Connection, task_id: str, pr_url: str) -> TupleRow | None:
    """The head of this pull request of the task's and its last commit that changed the work, as a status last said
    them, or the commit it opened at when none did. None when neither is known."""
    return conn.execute(
        "SELECT coalesce(pull_head, head_sha), coalesce(pull_work, head_sha) FROM tasks.task "
        "WHERE id = %s AND pr_url = %s AND coalesce(pull_head, head_sha) IS NOT NULL",
        (task_id, pr_url),
    ).fetchone()


# The columns of a task that another package's query joins: the query puts this where the table's name would be, and
# each name in it stays when the table changes.
TASKS_TO_JOIN: LiteralString = (
    "SELECT id, goal_id, external_ref, owner, repo, title, words, status, status_changed_at, reason_kind, "
    "reason_facts, pr_url, created_at, updated_at, status_revision FROM tasks.task"
)
