"""Health's source records in the switch transaction, independent of the collectors' cursors."""

from collections.abc import Iterator
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row


def positions(conn: psycopg.Connection, cursors: list[int]) -> dict[int, str]:
    """A nonzero cursor must identify a real event of the kind its reader consumes."""
    return dict(conn.execute("SELECT position, event_type FROM events.event WHERE position = ANY(%s)", (cursors,)))


def observations(conn: psycopg.Connection, positions: list[int]) -> dict[int, str]:
    """Resolve retries to the original receipt without relying on the position of the latest copy."""
    return dict(
        conn.execute(
            "SELECT position, payload->>'observation_id' FROM events.event "
            "WHERE event_type='service_problem' AND position = ANY(%s)",
            (positions,),
        )
    )


def pages(conn: psycopg.Connection, name: str, since: datetime, size: int) -> Iterator[list[dict[str, Any]]]:
    """Start at the retention floor on every replay. Positions need not commit in order."""
    with conn.cursor(name="health_source", row_factory=dict_row) as cur:
        cur.execute(
            "SELECT position, source, schema_version, time_utc, payload FROM events.event "
            "WHERE event_type = %s AND time_utc >= %s ORDER BY position",
            (name, since),
        )
        while page := cur.fetchmany(size):
            yield page


def settings(conn: psycopg.Connection, sources: tuple[str, ...]) -> list[tuple[str, int, datetime, int, dict]]:
    """Match the latest report by producer time, including late commits below a reader's position."""
    return conn.execute(
        "SELECT DISTINCT ON (source) source, position, time_utc, schema_version, payload FROM events.event "
        "WHERE event_type='settings_checked' AND source = ANY(%s) ORDER BY source, time_utc DESC, position DESC",
        (list(sources),),
    ).fetchall()


def edge_boundary(conn: psycopg.Connection, checked: datetime) -> tuple[int, dict[str, Any]] | None:
    """A newer UTC check can appear at a lower position. Each publication follows the check it records."""
    return conn.execute(
        "SELECT position, payload FROM events.event WHERE event_type = 'health_edge_coverage' "
        "AND source = 'planner' AND time_utc >= %s ORDER BY payload->>'checked' DESC, position DESC LIMIT 1",
        (checked,),
    ).fetchone()


def minutes(conn: psycopg.Connection, since: datetime) -> Iterator[tuple[int, str, str, int, dict[str, Any]]]:
    """Only the last revision of each route-minute contributes to the decision."""
    with conn.cursor(name="published_minutes") as cur:
        cur.execute(
            """SELECT DISTINCT ON (payload->>'minute', payload->>'route')
                      position, payload->>'minute', payload->>'route', (payload->>'revision')::bigint,
                      payload - 'minute' - 'route' - 'revision'
               FROM events.event
               WHERE event_type='health_edge_minute' AND source='planner' AND time_utc >= %s
                 AND payload->>'minute' >= %s
               ORDER BY payload->>'minute', payload->>'route', (payload->>'revision')::bigint DESC, position DESC""",
            (since, since.isoformat()),
        )
        yield from cur
