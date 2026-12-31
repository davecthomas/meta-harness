"""Settled log evidence for the comparison. This reader never claims a live Health receipt.

Each continuous process sends its own list of expected observations, including on idle turns.
A different process cannot cover a hole in that list or stand in for a missing final report.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from meta_harness import db, outside, problems
from meta_harness.edge import slow
from meta_harness.events import problem
from meta_harness.health import checks, deploys, event_checks, reading, rules, store

# The edge reports on requests, and the event service cannot report through itself.
SOURCES = ("planner", "tasks", "scheduler", "worker")
LAG = timedelta(minutes=5)
_TYPES = f"{problem.EVENT},{problem.INTERVAL}"


@dataclass(frozen=True)
class Report:
    key: str
    signature: str
    source: str
    kind: str
    at: datetime
    operation: str | None
    fix_at: str | None


@dataclass(frozen=True)
class Coverage:
    """The uninterrupted suffix all running copies can vouch for, not the age of the latest log."""

    since: datetime
    end: datetime
    valid_until: datetime
    complete: bool
    quiet_through: datetime | None = None


def _eligible(payload: dict[str, Any]) -> bool:
    """Apply the writer's filter on replay too. Edge latency has its own measurements."""
    logger = payload["logger"]
    if slow.hourly(logger):
        return False
    level = logging.getLevelNamesMapping().get(payload["level"], 0)
    record = logging.LogRecord(logger, level, payload["path"], payload["line"], payload["message"], (), None)
    record.problem = payload.get("mark")
    return problems.reportable(record)


def scope(payload: dict[str, Any], kind: str, place: str | None) -> str:
    """Keep the worker's task link intact. A log signature identifies a call, not an execution."""
    if failure := payload.get("failure"):
        return failure["scoped_key"]
    source, signature = payload["source_id"], payload["signature"]
    if kind == rules.SETUP and place:
        if place.startswith("environment:") or (place.startswith("config:") and "." in place):
            return f"{source}:{place}"
        if place.startswith("github_app:"):
            return f"{source}:{signature}:{place}"
    if kind == rules.OUTAGE and (system := outside.classify(payload["message"])):
        return f"{source}:{system.id}:{signature}"
    return f"{source}:{signature}"


def _report(
    conn: psycopg.Connection,
    position: int,
    payload: dict[str, Any],
    times: tuple[datetime, datetime],
    sent: datetime,
    now: datetime,
    operations: list[tuple[str, str | None]],
) -> None:
    first, last = times
    mark = payload.get("mark", rules.DEFECT)
    kind = rules.OUTAGE if mark == problems.OUTSIDE else mark
    place = payload.get("fix_at")
    if kind != rules.SETUP or not place or not problems.FIX_AT.fullmatch(place):
        place = None
    # These reports identify a direct check the planner must still match during a restart.
    direct = kind == rules.SETUP and place and (checks.setting(payload) or checks.permissions(place))
    monitoring = bool(direct) or payload["path"] in (event_checks.ARRIVAL, event_checks.LOSS, event_checks.CHANGES)
    conn.execute(
        "INSERT INTO planner.health_report "
        "(position, observation_id, source_id, scoped_key, signature, kind, first_at, last_at, occurrences, "
        "operations, fix_at, eligible, monitoring, reported_at, received_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
        (
            position,
            payload["observation_id"],
            payload["source_id"],
            scope(payload, kind, place),
            payload["signature"],
            kind,
            first,
            last,
            payload["count"],
            Jsonb(operations) if operations else None,
            place,
            _eligible(payload),
            monitoring,
            sent,
            now,
        ),
    )


def _record(conn: psycopg.Connection, event: dict[str, Any], sent: datetime | None, now: datetime) -> None:
    source, version, payload = event["source"], event.get("schema_version"), event.get("payload")
    if (source not in SOURCES and source != "console") or (sent and sent <= now - store.WEEK):
        return
    position = reading.position(event)
    if sent is not None and isinstance(payload, dict) and type(version) is int and event["event_type"] == problem.EVENT:
        # Older writers have no observation IDs or per-process receipts. Keep them in live history only.
        if 1 <= version < problem.VERSION:
            return
        if version == problem.VERSION and (times := problem.interval(payload, sent, source)):
            _report(conn, position, payload, times, sent, now, problem.operations(event, times))
            return
    if source == "console":
        # The edge has no scheduled heartbeat. Its proof comes from matching request logs.
        return
    if (
        sent is not None
        and isinstance(payload, dict)
        and type(version) is int
        and event["event_type"] == problem.INTERVAL
        and version == 1
        and problem.valid_interval(payload, sent, source)
    ):
        since, through = datetime.fromisoformat(payload["since"]), datetime.fromisoformat(payload["through"])
        if through <= now - store.WEEK:
            return
        process, expected = payload["process_id"], payload["observations"]
        incomplete, stopped = payload["incomplete"], payload["stopped"]
    else:
        # Never interpret a future schema as an empty interval, even during a rolling upgrade.
        since = through = sent or now - reading.SETTLED
        process, expected, incomplete, stopped = None, [], True, False
    conn.execute(
        "INSERT INTO planner.health_report_interval "
        "(position, source_id, process_id, since, through, observations, incomplete, stopped, reported_at, received_at) "
        "VALUES (%s,%s,%s,%s,%s,%s::uuid[],%s,%s,%s,%s) ON CONFLICT DO NOTHING",
        (position, source, process, since, through, expected, incomplete, stopped, sent or through, now),
    )


def _page(events: Any, after: int, now: datetime) -> tuple[int, bool]:
    """Commit a bounded page at a time. Readers see the new pages only once checked_at advances."""
    page = events.read(after, store.PAGE, event_type=_TYPES, since=(now - store.WEEK).isoformat())["events"]
    settled = reading.settled(page, now)
    if not settled:
        return after, True
    positions = [reading.position(event) for event, _ in settled]
    with db.session() as conn:
        seen = conn.execute(
            "SELECT position FROM planner.health_report WHERE position = ANY(%s) "
            "UNION ALL SELECT position FROM planner.health_report_interval WHERE position = ANY(%s)",
            (positions, positions),
        )
        known = {row[0] for row in seen}
        for event, sent in settled:
            if reading.position(event) not in known:
                _record(conn, event, sent, now)
    return positions[-1], len(settled) < store.PAGE


def _forget(conn: psycopg.Connection, cutoff: datetime) -> None:
    """Keep the match when a report and its interval cross the retention floor on different passes."""
    conn.execute(
        """
        WITH expired AS (
            DELETE FROM planner.health_report WHERE reported_at <= %s RETURNING source_id, observation_id
        ), matched AS (
            SELECT i.position, array_agg(e.observation_id) AS ids
            FROM planner.health_report_interval i
            CROSS JOIN LATERAL unnest(i.observations) expected(id)
            JOIN expired e ON e.source_id = i.source_id AND e.observation_id = expected.id
            WHERE i.through > %s AND cardinality(i.observations) > 0
            GROUP BY i.position
        )
        UPDATE planner.health_report_interval i SET confirmed = i.confirmed || m.ids
        FROM matched m WHERE i.position = m.position
        """,
        (cutoff, cutoff),
    )
    conn.execute(
        """
        WITH expired AS (
            DELETE FROM planner.health_report_interval WHERE through <= %s RETURNING source_id, observations
        )
        UPDATE planner.health_report r SET listed = true
        FROM (SELECT source_id, unnest(observations) AS id FROM expired) e
        WHERE r.source_id = e.source_id AND r.observation_id = e.id
        """,
        (cutoff,),
    )


def _collect(events: Any, now: datetime) -> None:
    with db.session() as conn:
        reader = conn.execute("SELECT position, revisit FROM planner.health_report_reader").fetchone()
        assert reader is not None
        position, revisit = reader
        _forget(conn, now - store.WEEK)
    try:
        # Keep moving forward even while an older hole is being repaired. The second read
        # eventually revisits the entire retained log, not just an arbitrary position overlap.
        if position:
            revisit, done = _page(events, revisit, now)
            if done or revisit >= position:
                revisit = 0
        caught_up = False
        for _ in range(store.PAGES):
            position, caught_up = _page(events, position, now)
            if caught_up:
                break
    except Exception:
        with db.session() as conn:
            conn.execute("UPDATE planner.health_report_reader SET caught_up = false")
        raise
    with db.session() as conn:
        conn.execute(
            "UPDATE planner.health_report_reader SET position = %s, revisit = %s, checked_at = %s, caught_up = %s",
            (position, revisit, now, caught_up),
        )


async def collect(events: Any) -> None:
    """Read through the planner's event client without holding the event loop during a retry."""
    await asyncio.to_thread(_collect, events, datetime.now(UTC))


def reports(conn: psycopg.Connection, now: datetime) -> list[Report]:
    """Use each timed operation, never one per named task or per unit of the batch count.

    In a batch without IDs the final occurrence is timed exactly. During a restart only a separately
    timed first occurrence can stand in for it. No other part of a mixed batch is inferred.
    """
    cutoff = now - store.WEEK
    windows = deploys.windows(conn, cutoff)
    rows = conn.execute(
        "SELECT scoped_key, signature, source_id, kind, first_at, last_at, operations, fix_at, monitoring, position "
        "FROM planner.health_report WHERE eligible AND last_at > %s AND last_at <= %s "
        "AND received_at <= (SELECT checked_at FROM planner.health_report_reader)",
        (cutoff, now),
    )
    found: list[tuple[datetime, int, Report]] = []
    for key, signature, source, kind, first, last, operations, place, monitoring, position in rows:
        if operations:
            occurrences = [(datetime.fromisoformat(stamp), identity) for stamp, identity in operations]
        else:
            occurrences = [(last, None), (first, None)]
        for at, operation in occurrences:
            if at <= cutoff or (not monitoring and deploys.inside(rules.Sighting(at, source, "", 1), windows)):
                continue
            found.append((at, position, Report(key, signature, source, kind, at, operation, place)))
            if not operations:
                break
    return [report for _, _, report in sorted(found, key=lambda entry: entry[:2])]


@dataclass(frozen=True)
class _Span:
    start: datetime
    end: datetime
    stopped: bool


def _excluded(start: datetime, end: datetime, windows: list[deploys.Window]) -> bool:
    """Only a gap entirely inside the union of restart windows can be bridged."""
    for window in windows:
        if window.start <= start <= window.end:
            start = window.end
            if start >= end:
                return True
    return False


def _coverage(
    spans: list[_Span],
    gaps: list[tuple[datetime, datetime]],
    unlisted: list[datetime],
    caught_up: bool,
    now: datetime,
    windows: list[deploys.Window],
) -> Coverage:
    if not spans:
        # The retention floor carries no covered time. Never advertise a current cursor
        # for a service that has sent nothing.
        end = now - store.WEEK
        return Coverage(end, end, end, False)
    running = [s.end for s in spans if not s.stopped]
    # A stopped copy no longer owes a heartbeat. Until the next start, a clean stop
    # alone cannot establish that this service is still running.
    end = min(running) if running else max(s.end for s in spans)
    since, through = spans[0].start, spans[0].end
    # The last interval before a restart may just have aged out.
    floor = now - store.WEEK
    if since > floor and _excluded(floor, since, windows):
        since = floor
    # A batch can precede its list, but a list claiming quiet through its send cannot
    # be complete. Do not charge the process for reports beyond its last interval.
    for at in unlisted:
        if since <= at <= end and not _excluded(at, at, windows):
            gaps.append((at, at))
    for span in spans[1:]:
        if span.start > through and not _excluded(through, span.start, windows):
            gaps.append((through, span.start))
        through = max(through, span.end)
    # New evidence after a gap starts a fresh observation window. A late receipt can
    # join both sides again. A hole at the frontier leaves only the last good time.
    for start, stop in sorted(gaps, key=lambda gap: gap[1], reverse=True):
        if stop < end:
            since = max(since, stop)
            break
        caught_up = False
        end = min(end, start)
    deadline = end + LAG + timedelta.resolution
    return Coverage(min(end, since), end, deadline, bool(running and caught_up and now < deadline))


def coverage(conn: psycopg.Connection, now: datetime) -> dict[str, Coverage]:
    """Check every interval against receipts from the same source, independently of the event stream."""
    reader = conn.execute("SELECT caught_up, checked_at FROM planner.health_report_reader").fetchone()
    assert reader is not None
    caught_up, checked = reader
    cutoff = now - store.WEEK
    windows = sorted(deploys.windows(conn, cutoff), key=lambda w: w.start)
    spans: dict[str, list[_Span]] = {source: [] for source in SOURCES}
    gaps: dict[str, list[tuple[datetime, datetime]]] = {source: [] for source in SOURCES}
    # Return just each process's bounds and exceptions, not a week of idle heartbeats.
    rows = conn.execute(
        """
        WITH intervals AS (
            SELECT source_id, process_id, since, through, stopped,
                   min(since) OVER (PARTITION BY source_id, process_id) AS started,
                   lag(through) OVER process AS previous, lead(since) OVER process AS following,
                   incomplete OR (cardinality(observations) > 0 AND EXISTS (
                       SELECT FROM unnest(observations) expected(id)
                       WHERE NOT (expected.id = ANY(i.confirmed)) AND NOT EXISTS (
                           SELECT FROM planner.health_report r
                           WHERE r.observation_id = expected.id AND r.source_id = i.source_id
                             AND r.received_at <= %s
                       )
                   )) AS missing
            FROM planner.health_report_interval i WHERE through > %s AND through <= %s AND received_at <= %s
            WINDOW process AS (PARTITION BY source_id, process_id ORDER BY since, through, position)
        )
        SELECT source_id, process_id, started, since, through, stopped, previous, following, missing
        FROM intervals WHERE following IS NULL OR previous < since OR missing
        ORDER BY started
        """,
        (checked, cutoff, now, checked),
    )
    for source, process, started, since, through, stopped, previous, following, missing in rows:
        if process is None:
            gaps[source].append((since, through))
            continue
        if following is None:
            spans[source].append(_Span(max(started, cutoff), through, stopped))
        if previous and previous < since and not _excluded(previous, since, windows):
            gaps[source].append((previous, since))
        if missing and not _excluded(since, through, windows):
            gaps[source].append((since, through))
    unlisted: dict[str, list[datetime]] = {source: [] for source in SOURCES}
    for source, sent in conn.execute(
        """
        WITH listed AS (
            SELECT source_id, unnest(observations) AS observation_id
            FROM planner.health_report_interval
            WHERE through <= %s AND received_at <= %s AND cardinality(observations) > 0
        )
        SELECT source_id, reported_at FROM planner.health_report r
        WHERE reported_at > %s AND received_at <= %s AND NOT listed AND source_id <> 'console' AND NOT EXISTS (
            SELECT FROM listed l WHERE l.source_id = r.source_id AND l.observation_id = r.observation_id
        )
        """,
        (now, checked, cutoff, checked),
    ):
        unlisted[source].append(sent)
    return {
        source: _coverage(spans[source], gaps[source], unlisted[source], caught_up, now, windows) for source in SOURCES
    }
