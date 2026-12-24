"""What other packages ask of this package's tables: each function runs one statement on the caller's connection, and each piece is one table's columns for a join. It imports no Muxxy code (tests/test_table_owners.py)."""

from typing import Any

import psycopg
from psycopg.rows import dict_row


def recorded_access(conn: psycopg.Connection, goal_id: str) -> dict[str, Any] | None:
    """What says whose GitHub access a goal uses (acting.of): whom it acts as, its owner and its repos."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT acts_as, owner, created_by, repos FROM planner.goal WHERE id = %s", (goal_id,))
        return cur.fetchone()


def set_acts_as(conn: psycopg.Connection, goal_id: str, identity: str) -> None:
    """Records the operator a goal acts as."""
    conn.execute("UPDATE planner.goal SET acts_as = %s WHERE id = %s", (identity, goal_id))
