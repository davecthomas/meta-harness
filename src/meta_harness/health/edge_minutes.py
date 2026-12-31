"""Reconcile edge requests by identity and replace only the minutes touched by new facts."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from meta_harness import errors
from meta_harness.events.client import new_event, stable_event_id
from meta_harness.health import deploys, latency, policy

MINUTE = timedelta(minutes=1)
_SLOW_NS = policy.LatencyPolicy().slow_after // timedelta(microseconds=1) * 1000


def floor(at: datetime) -> datetime:
    return at.astimezone(UTC).replace(second=0, microsecond=0)


def queue(conn: psycopg.Connection, name: str, payload: dict[str, Any], *key: object) -> None:
    """Commit the exact event with the facts. A lost reply must retry the same ID and payload."""
    event = new_event(name, "planner", payload, event_id=stable_event_id(name, *key))
    conn.execute("INSERT INTO planner.health_edge_pending (event) VALUES (%s)", (Jsonb(event),))


def record(conn: psycopg.Connection, rows: list[dict[str, Any]], now: datetime) -> None:
    """A trace can span several requests. A match must be unique in both directions, including after late arrivals."""
    distinct = {(row["measured"], row["identity"]): row for row in rows}
    if any(distinct[row["measured"], row["identity"]] != row for row in rows):
        raise errors.OutsideError("Two edge records disagree about the same request.")
    conn.execute(
        """
        INSERT INTO planner.health_edge_record AS r (measured, identity, revision, trace, occurred_at, facts, received_at)
        SELECT *, %s FROM jsonb_to_recordset(%s) AS incoming(
            measured boolean, identity text, revision text, trace text, occurred_at timestamptz, facts jsonb)
        ON CONFLICT (measured, identity) DO UPDATE SET conflict = true, changed = true
        WHERE (r.revision, r.trace, r.occurred_at, r.facts) IS DISTINCT FROM
              (excluded.revision, excluded.trace, excluded.occurred_at, excluded.facts)
        """,
        (now, Jsonb(list(distinct.values()))),
    )
    conn.execute(
        """
        WITH touched AS (
            SELECT DISTINCT revision, trace FROM planner.health_edge_record WHERE changed
        ), records AS (
            SELECT r.*, facts->>'span' AS span, facts->>'method' AS method, (facts->>'status')::int AS status
            FROM planner.health_edge_record r JOIN touched USING (revision, trace)
        ), possible AS (
            SELECT m.identity AS observation, p.identity AS request, p.status,
                   count(*) OVER (PARTITION BY m.identity) AS requests,
                   count(*) OVER (PARTITION BY p.identity) AS measurements
            FROM records m JOIN records p USING (revision, trace, method)
            WHERE m.measured AND NOT p.measured AND NOT (m.conflict OR p.conflict)
              AND (m.span = p.span OR m.span IS NULL OR p.span IS NULL)
              AND m.facts->'probe' = p.facts->'probe'
              AND (m.facts->>'probe' <> 'true' OR p.status = m.status)
              AND m.occurred_at BETWEEN p.occurred_at - interval '1 second' AND p.occurred_at + interval '1 hour'
        ), pairs AS (
            SELECT * FROM possible WHERE requests = 1 AND measurements = 1
        ), matched AS (
            SELECT true AS measured, observation AS identity, status FROM pairs
            UNION ALL
            SELECT false, request, status FROM pairs
        ), results AS (
            SELECT r.measured, r.identity, p.identity IS NOT NULL AS matched,
                   r.measured AND (r.status IS NULL OR r.status >= 500 OR r.status = 408
                       OR r.facts->>'outcome' = 'timeout' OR coalesce(p.status >= 500 OR p.status = 408, false)) AS failed
            FROM records r LEFT JOIN matched p USING (measured, identity)
        )
        UPDATE planner.health_edge_record r SET matched = v.matched, failed = v.failed, changed = true
        FROM results v WHERE (r.measured, r.identity) = (v.measured, v.identity)
          AND (r.matched, r.failed) IS DISTINCT FROM (v.matched, v.failed)
        """
    )


def windows(conn: psycopg.Connection, since: datetime) -> list[list[str]]:
    """A later deploy report can change an already published minute."""
    return sorted([w.start.isoformat(), w.end.isoformat()] for w in deploys.windows(conn, since))


def unpack(windows: list[list[str]]) -> tuple[deploys.Window, ...]:
    return tuple(deploys.Window(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in windows)


def _totals(rows: list[tuple[datetime, int, bool]]) -> dict[str, Any]:
    reads = [(at, ns) for at, ns, failed in rows if not failed]
    slow = [at.isoformat() for at, ns in reads if ns > _SLOW_NS]
    failures = [at.isoformat() for at, _, failed in rows if failed]
    return {
        "reads": len(reads),
        "slow": len(slow),
        "slowest_ns": max((ns for _, ns in reads), default=0),
        "first_slow": min(slow, default=None),
        "last_slow": max(slow, default=None),
        "failures": len(failures),
        "last_failure": max(failures, default=None),
        "measurement_version": 1,
    }


def _publish(conn: psycopg.Connection, minute: datetime, route: str, totals: dict[str, Any]) -> None:
    row = conn.execute(
        """INSERT INTO planner.health_edge_minute AS m (minute, route, totals) VALUES (%s, %s, %s)
           ON CONFLICT (minute, route) DO UPDATE SET totals = excluded.totals, revision = m.revision + 1
           WHERE m.totals IS DISTINCT FROM excluded.totals RETURNING revision""",
        (minute, route, Jsonb(totals)),
    ).fetchone()
    if row:
        payload = dict(totals, minute=minute.isoformat(), route=route, revision=row[0])
        queue(conn, "health_edge_minute", payload, minute.isoformat(), route, row[0])


def revise(conn: psycopg.Connection, end: datetime, previous: list[list[str]], current: list[list[str]]) -> None:
    """Split minutes at restart boundaries. Keep the raw rows even when the whole minute is excluded."""
    for start, stop in {tuple(w) for w in previous} ^ {tuple(w) for w in current}:
        conn.execute(
            "UPDATE planner.health_edge_record SET changed = true WHERE measured AND occurred_at BETWEEN %s AND %s",
            (start, stop),
        )
    changed = conn.execute(
        "UPDATE planner.health_edge_record SET changed = false WHERE changed AND occurred_at < %s "
        "RETURNING measured, occurred_at",
        (end,),
    ).fetchall()
    minutes = {floor(at) for measured, at in changed if measured}
    if not minutes:
        return
    rows = conn.execute(
        """
        SELECT occurred_at, facts->>'route', (facts->>'duration_ns')::bigint, failed
        FROM unnest(%s::timestamptz[]) AS start
        JOIN planner.health_edge_record ON occurred_at >= start AND occurred_at < start + interval '1 minute'
        WHERE measured AND facts->>'route' IS NOT NULL AND (failed OR (facts->>'status')::int < 400)
        """,
        (sorted(minutes),),
    )
    excluded = unpack(current)
    groups: dict[tuple[datetime, str], list[tuple[datetime, int, bool]]] = defaultdict(list)
    for at, route, ns, failed in rows:
        group = groups[floor(at), route]
        if not any(w.start <= at <= w.end for w in excluded):
            group.append((at.astimezone(UTC), ns, failed))
    for (minute, route), group in sorted(groups.items()):
        _publish(conn, minute, route, _totals(group))


def minute(start: datetime, route: str, totals: dict[str, Any]) -> latency.Minute:
    """Round up only for the timedelta interface so even one nanosecond over the limit stays slow."""
    return latency.Minute(
        start,
        totals["reads"],
        totals["slow"],
        datetime.fromisoformat(totals["first_slow"]) if totals["first_slow"] else None,
        datetime.fromisoformat(totals["last_slow"]) if totals["last_slow"] else None,
        timedelta(microseconds=(totals["slowest_ns"] + 999) // 1000),
        totals["failures"],
        totals["measurement_version"],
        datetime.fromisoformat(totals["last_failure"]) if totals["last_failure"] else None,
        route,
    )
