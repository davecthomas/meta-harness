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


def email_kept(conn: psycopg.Connection, email: str) -> list[dict[str, str]]:
    """The email as the console spells it, of a user who may still sign in. Empty when no such user has it."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT email FROM planner.console_user WHERE lower(email) = lower(%s) AND status <> 'deprovisioned'",
            (email,),
        )
        return cur.fetchall()


def emails_that_sign_in(conn: psycopg.Connection) -> list[dict[str, str]]:
    """The email of each user who may still sign in, in order."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT email FROM planner.console_user WHERE status <> 'deprovisioned' ORDER BY email", ())
        return cur.fetchall()


def role_and_status(conn: psycopg.Connection, email: str) -> dict[str, str] | None:
    """The role a console user has now ("muxxy_dev" for a Muxxy dev who is no admin) and their status, for a live
    connection's access check (access.Guard). None when no user has the email."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT CASE WHEN role = 'user' AND muxxy_dev THEN 'muxxy_dev' ELSE role END AS role, status "
            "FROM planner.console_user WHERE lower(email) = lower(%s)",
            (email,),
        )
        return cur.fetchone()
