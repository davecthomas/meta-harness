"""Task identities and attempt versions for the System Health switch."""

from collections.abc import Iterator

import psycopg
from psycopg.rows import dict_row


def sending(conn: psycopg.Connection, task_id: str) -> bool:
    """Remember a legacy start before Temporal can accept it, including a reply the scheduler loses."""
    return bool(
        conn.execute(
            "UPDATE tasks.task SET legacy_start_attempt=retries WHERE id=%s AND status='queued' AND NOT cancel_requested",
            (task_id,),
        ).rowcount
    )


def hold_queued(conn: psycopg.Connection, ids: list[str]) -> None:
    """A concurrent dispatch must invalidate the serializable snapshot before repair links change."""
    if ids:
        conn.execute("SELECT id FROM tasks.task WHERE id=ANY(%s) ORDER BY id FOR UPDATE", (ids,))


def tasks(conn: psycopg.Connection, refs: list[str], goals: list[str], ids: list[str], page: int) -> Iterator[dict]:
    """Include retries and every descendant, even when a child no longer names its goal."""
    with conn.cursor(name="repair_tasks", row_factory=dict_row) as cur:
        cur.itersize = page
        yield from cur.execute(
            "WITH RECURSIVE repairs AS ("
            "SELECT id FROM tasks.task WHERE external_ref=ANY(%s) OR goal_id=ANY(%s) OR id=ANY(%s) "
            "UNION SELECT t.id FROM tasks.task t JOIN repairs r ON t.parent_task_id=r.id) "
            "SELECT id, external_ref, goal_id, parent_task_id, task_type, status, status_revision, retries, "
            "cancel_requested, legacy_start_attempt FROM tasks.task JOIN repairs USING (id) ORDER BY id",
            (refs, goals, ids),
        )
