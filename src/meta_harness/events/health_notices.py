"""Filing events as seen by the switch transaction, including events outside the Inbox window."""

from datetime import datetime
from uuid import UUID

import psycopg


def filed(conn: psycopg.Connection, after: int, limit: int) -> list[tuple[int, UUID, datetime, str, str, str]]:
    """Read just the facts needed to identify a filing in the local snapshot."""
    return conn.execute(
        "SELECT position, event_id, time_utc, payload->>'signature', payload->>'ref', payload->>'by' "
        "FROM events.event WHERE event_type = 'health_issue_filed' AND position > %s ORDER BY position LIMIT %s",
        (after, limit),
    ).fetchall()
