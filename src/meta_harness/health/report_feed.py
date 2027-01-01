"""Settled log evidence for the comparison. This reader never claims a live Health receipt.

A service sends a report only when it has a problem. So what the planner has read of the event log says how far each
service is known to be quiet (`coverage`).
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
from meta_harness.events import following, problem
from meta_harness.health import checks, deploys, event_checks, feeds, reading, rules, store

# The edge reports on requests, and the event service cannot report through itself.
SOURCES = ("planner", "tasks", "scheduler", "worker")
# How far what is read trails the clock: the reader leaves the newest events until they have settled, and a service may
# hold a record before it sends it.
BEHIND = reading.SETTLED + timedelta(seconds=problems.REPORT_SECONDS)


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
    """The time whose problems the planner has read, not the age of the latest log. complete: whether it holds, or the
    planner cannot say. checked_at: when the reader last reached the end of the log."""

    since: datetime
    end: datetime
    complete: bool
    quiet_through: datetime | None = None
    checked_at: datetime | None = None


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
) -> bool:
    first, last = times
    mark = payload.get("mark", rules.DEFECT)
    kind = rules.OUTAGE if mark == problems.OUTSIDE else mark
    place = payload.get("fix_at")
    if kind != rules.SETUP or not place or not problems.FIX_AT.fullmatch(place):
        place = None
    # These reports identify a direct check the planner must still match during a restart.
    direct = kind == rules.SETUP and place and (checks.setting(payload) or checks.permissions(place))
    monitoring = bool(direct) or payload["path"] in (event_checks.ARRIVAL, event_checks.LOSS, event_checks.CHANGES)
    added = conn.execute(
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
    return bool(added.rowcount)


def _record(conn: psycopg.Connection, event: dict[str, Any], sent: datetime | None, now: datetime) -> bool:
    """Keep a report, and say whether it is new. An older writer's has no observation ID, so it stays in the live
    history only."""
    source, payload = event["source"], event.get("payload")
    if (source not in SOURCES and source != "console") or sent is None or sent <= now - store.WEEK:
        return False
    if event.get("schema_version") != problem.VERSION or not isinstance(payload, dict):
        return False
    times = problem.interval(payload, sent, source)
    if not times:
        return False
    return _report(conn, reading.position(event), payload, times, sent, now, problem.operations(event, times))


@dataclass(frozen=True)
class _Page:
    """One page that was read: the position it reached, whether it was the last one, how many reports it kept, and when
    the first event it left was sent, for one too new to have settled."""

    position: int
    last: bool
    kept: int = 0
    left_at: datetime | None = None


def _page(events: Any, after: int, now: datetime) -> _Page:
    """Commit a bounded page at a time. Readers see the new pages only once checked_at advances."""
    page = events.read(after, store.PAGE, event_type=problem.EVENT, since=(now - store.WEEK).isoformat())["events"]
    settled = reading.settled(page, now)
    left = sorted(page, key=reading.position)[len(settled) :]
    left_at = reading.at(left[0]) if left else None
    if not settled:
        return _Page(after, True, left_at=left_at)
    positions = [reading.position(event) for event, _ in settled]
    with db.session() as conn:
        seen = conn.execute("SELECT position FROM planner.health_report WHERE position = ANY(%s)", (positions,))
        known = {row[0] for row in seen}
        kept = sum(_record(conn, event, sent, now) for event, sent in settled if reading.position(event) not in known)
    return _Page(positions[-1], len(settled) < store.PAGE, kept, left_at)


def _collect(events: Any, now: datetime) -> None:
    with db.session() as conn:
        reader = conn.execute(
            "SELECT position, revisit, caught_up, left_at FROM planner.health_report_reader"
        ).fetchone()
        assert reader is not None
        position, revisit, was_read, was_left = reader
        conn.execute("DELETE FROM planner.health_report WHERE reported_at <= %s", (now - store.WEEK,))
    kept = 0
    try:
        # Keep moving forward even while an older hole is being repaired. The second read
        # eventually revisits the entire retained log, not just an arbitrary position overlap.
        if position:
            again = _page(events, revisit, now)
            kept += again.kept
            revisit = 0 if again.last or again.position >= position else again.position
        while True:
            page = _page(events, position, now)
            position, kept = page.position, kept + page.kept
            if page.last:
                break
    except Exception:
        with db.session() as conn:
            conn.execute("UPDATE planner.health_report_reader SET caught_up = false")
        if was_read:
            feeds.changed(events, feeds.REPORTS)
        raise
    with db.session() as conn:
        conn.execute(
            "UPDATE planner.health_report_reader SET position = %s, revisit = %s, checked_at = %s, caught_up = true, "
            "left_at = %s",
            (position, revisit, now, page.left_at),
        )
    # An event the last read left held back how far the coverage reaches, whether or not it was a report.
    if kept or not was_read or (was_left and was_left != page.left_at):
        feeds.changed(events, feeds.REPORTS)


async def collect(events: Any) -> None:
    """Read through the planner's event client without holding the event loop during a retry."""
    await asyncio.to_thread(_collect, events, datetime.now(UTC))


def until_settled() -> float | None:
    """The seconds until the first event the reader left may be read, or None when it left none. None also after a
    read that failed, since the pass tries that again by itself."""
    with db.session() as conn:
        reader = conn.execute("SELECT caught_up, left_at FROM planner.health_report_reader").fetchone()
    assert reader is not None
    caught_up, left_at = reader
    if not caught_up or left_at is None:
        return None
    return max(0.0, (left_at + reading.SETTLED - datetime.now(UTC)).total_seconds())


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


def coverage(conn: psycopg.Connection, now: datetime) -> dict[str, Coverage]:
    """How far the planner has read each service's problems: the same for all, since one reader reads one log. A service
    that reported nothing had no problem, and one that stopped working is systemd's to restart (watchdog.py).

    Each report wakes the reader. So while the planner hears the event stream and the last read worked, no news means no
    problem, and what is read keeps up with the clock. It stops before an event the reader left to settle."""
    reader = conn.execute("SELECT caught_up, checked_at, left_at FROM planner.health_report_reader").fetchone()
    assert reader is not None
    caught_up, checked, left_at = reader
    complete = caught_up and following.hears()
    reached = now if complete else checked or now - store.WEEK
    if left_at is not None:
        reached = min(reached, left_at + reading.SETTLED)
    end = reached - BEHIND
    return dict.fromkeys(SOURCES, Coverage(end - store.WEEK, end, complete, checked_at=checked))


def next_reached(conn: psycopg.Connection, now: datetime) -> datetime | None:
    """When what is read reaches the next report it is still behind, or None when there is none. Only then can the
    report count, since another service may still hold an earlier one."""
    row = conn.execute(
        "SELECT min(last_at) FROM planner.health_report WHERE eligible AND last_at > %s", (now - BEHIND,)
    ).fetchone()
    return row[0] + BEHIND if row and row[0] else None
