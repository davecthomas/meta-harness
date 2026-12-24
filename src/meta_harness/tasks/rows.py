"""What other packages ask of this package's tables: each function runs one statement on the caller's connection, and each piece is one table's columns for a join. It imports no Muxxy code (tests/test_table_owners.py)."""

from typing import Any

import psycopg
from psycopg.rows import dict_row


def goal_and_caller(conn: psycopg.Connection, task_id: str) -> dict[str, Any] | None:
    """The goal a task belongs to, and the label of the key that made it."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT goal_id, caller FROM tasks.task WHERE id = %s", (task_id,))
        return cur.fetchone()
