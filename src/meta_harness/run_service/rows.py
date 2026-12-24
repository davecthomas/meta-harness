"""What other packages ask of this package's tables: each function runs one statement on the caller's connection, and each piece is one table's columns for a join. It imports no Muxxy code (tests/test_table_owners.py)."""

from decimal import Decimal

import psycopg


def spent_by_task(conn: psycopg.Connection, task_ids: list[str]) -> list[tuple[str, Decimal]]:
    """What each of these tasks has spent on its runs, in dollars, by its id. A task with no run is left out."""
    return conn.execute(
        "SELECT task_id, COALESCE(sum(spent_usd), 0) FROM run_service.run WHERE task_id = ANY(%s) GROUP BY task_id",
        (task_ids,),
    ).fetchall()
