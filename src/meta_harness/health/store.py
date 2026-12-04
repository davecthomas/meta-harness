"""Each logged problem, kept for a week, with its kind and priority worked out again at each sweep.

`problems.recent` holds one day of `service_problem` events, and at most 300 of them, so it cannot say how long a
problem went on or how many tasks it named in a week. `ingest` reads each new event once, after the position it
read last (`health_cursor`), into one row for the problem and one for the sighting. `refresh` works out each
problem's kind and priority from its last week of sightings, and forgets sightings and problems older than that.
`sweep` does both, and is what the planner calls at each pass.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import db, problems
from meta_harness.health import rules

log = logging.getLogger("meta_harness.health")

# How many events one read takes, and how many reads one ingest makes at most: a backlog is read over sweeps.
PAGE = 500
PAGES = 20
# How long a problem and its sightings are kept: a week, and a day more so a week's counts are always whole.
KEPT = timedelta(days=8)
WEEK = timedelta(days=7)


def _at(event: dict[str, Any]) -> datetime:
    text = str(event.get("time_utc") or event.get("created_at") or "")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return datetime.now(UTC)


def _sighted(conn: psycopg.Connection, event: dict[str, Any]) -> None:
    """Records one service_problem event: its sighting, and its problem's row as the newest event says it.
    A version 1 event names its tasks and goals from its message, and says nothing of where it was logged."""
    payload = event.get("payload") or {}
    name = str(payload.get("signature") or "")
    if not name:
        return
    at = _at(event)
    message = str(payload.get("message") or "")
    named = payload.get("named")
    named = sorted({str(n) for n in named}) if isinstance(named, list) else sorted(set(problems.NAMED.findall(message)))
    mark = payload.get("mark") if payload.get("mark") in problems.MARKS else None
    service, level = str(payload.get("service") or "a service"), str(payload.get("level") or "ERROR")
    conn.execute(
        "INSERT INTO planner.health_problem (signature, service, logger, level, path, line, message, mark, "
        "first_seen, last_seen) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (signature) DO UPDATE SET service = EXCLUDED.service, "
        "logger = COALESCE(NULLIF(EXCLUDED.logger, ''), health_problem.logger), level = EXCLUDED.level, "
        "path = COALESCE(NULLIF(EXCLUDED.path, ''), health_problem.path), "
        "line = COALESCE(EXCLUDED.line, health_problem.line), message = EXCLUDED.message, "
        "mark = COALESCE(EXCLUDED.mark, health_problem.mark), "
        "first_seen = LEAST(health_problem.first_seen, EXCLUDED.first_seen), "
        "last_seen = GREATEST(health_problem.last_seen, EXCLUDED.last_seen), updated_at = now()",
        (
            name,
            service,
            str(payload.get("logger") or ""),
            level,
            str(payload.get("path") or ""),
            payload.get("line") if isinstance(payload.get("line"), int) else None,
            message,
            mark,
            at,
            at,
        ),
    )
    conn.execute(
        "INSERT INTO planner.health_sighting (signature, position, at, service, level, count, named) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (name, int(event["position"]), at, service, level, max(1, int(payload.get("count") or 1)), named),
    )


def ingest(conn: psycopg.Connection, events: Any) -> int:
    """Reads the service_problem events after the last position read, each once, and records them. Returns how
    many it read. A read that fails stops this ingest where it is; the next sweep goes on from there."""
    read = 0
    for _ in range(PAGES):
        with conn.transaction():
            row = conn.execute("SELECT position FROM planner.health_cursor WHERE id = 1 FOR UPDATE").fetchone()
            after = int(row[0]) if row else 0
            page = events.read(after, PAGE, event_type=problems.EVENT).get("events") or []
            for event in page:
                _sighted(conn, event)
            if page:
                last = max(int(e["position"]) for e in page)
                conn.execute("UPDATE planner.health_cursor SET position = %s WHERE id = 1", (last,))
        read += len(page)
        if len(page) < PAGE:
            break
    return read


def _sightings(conn: psycopg.Connection, since: datetime) -> dict[str, list[rules.Sighting]]:
    found: dict[str, list[rules.Sighting]] = {}
    rows = conn.execute(
        "SELECT signature, at, service, level, count, named FROM planner.health_sighting WHERE at >= %s", (since,)
    ).fetchall()
    for signature, at, service, level, count, named in rows:
        found.setdefault(signature, []).append(rules.Sighting(at, service, level, count, tuple(named or ())))
    return found


def refresh(
    conn: psycopg.Connection,
    outage: Callable[[dict[str, Any]], bool] = lambda problem: False,
    lines: rules.Lines = rules.Lines(),
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Works out each problem's kind and priority again from its last week, forgets what is older than that,
    and returns the problems. outage: whether an outside system's outage is behind a problem (actions.waits_out,
    given the problem's service, message and last_at)."""
    now = now or datetime.now(UTC)
    with conn.transaction():
        conn.execute("DELETE FROM planner.health_sighting WHERE at < %s", (now - KEPT,))
        conn.execute("DELETE FROM planner.health_problem WHERE last_seen < %s", (now - KEPT,))
        week = _sightings(conn, now - WEEK)
        with conn.cursor(row_factory=dict_row) as cur:
            found = cur.execute("SELECT * FROM planner.health_problem ORDER BY last_seen DESC").fetchall()
        for problem in found:
            seen = week.get(problem["signature"], [])
            behind = outage({**problem, "last_at": problem["last_seen"].isoformat()})
            of_kind = rules.kind(problem["mark"], seen, behind)
            was = rules.Priority(problem["priority"], problem["high_by"], problem["quiet_since"])
            now_is = rules.priority(of_kind, seen, lines, now, was)
            if (of_kind, now_is) != (problem["kind"], was):
                conn.execute(
                    "UPDATE planner.health_problem SET kind = %s, priority = %s, high_by = %s, quiet_since = %s, "
                    "updated_at = now() WHERE signature = %s",
                    (of_kind, now_is.priority, now_is.high_by, now_is.quiet_since, problem["signature"]),
                )
            problem.update(
                kind=of_kind, priority=now_is.priority, high_by=now_is.high_by, quiet_since=now_is.quiet_since
            )
    return found


def sweep(events: Any, outage: Callable[[dict[str, Any]], bool] = lambda problem: False) -> None:
    """Reads what was reported since the last sweep and works out every problem again. Never raises: system
    health is worth no sweep of the planner's, and a failure here is logged and tried again at the next."""
    try:
        with db.connect(autocommit=True) as conn:
            ingest(conn, events)
            refresh(conn, outage)
    except Exception as err:  # noqa: BLE001 - the planner's sweep goes on whatever happens here
        log.error("system health could not be worked out this pass: %s. It is tried again at the next", err)
