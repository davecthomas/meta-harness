"""The planner's edge pass. The latest probe can show trouble; only a second, delayed read can prove quiet."""

import asyncio
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from meta_harness import db, environment, errors, remote
from meta_harness.edge import slow
from meta_harness.health import edge_logs, edge_minutes, latency, policy, report_feed, rules
from meta_harness.health.edge_logs import ALLOWANCE, RECONCILE, WEEK
from meta_harness.health.edge_minutes import MINUTE, floor

_PERIOD = 2 * MINUTE


def _slot(now: datetime) -> datetime:
    return floor(now).replace(minute=now.minute // 2 * 2)


def _begin(now: datetime) -> tuple[datetime, datetime, bool]:
    """Keep the first deadline even when the network call never returns."""
    with db.session() as conn:
        conn.execute(
            "INSERT INTO planner.health_edge_cursor (started) VALUES (%s) ON CONFLICT DO NOTHING", (floor(now),)
        )
        cursor = conn.execute("SELECT started, checked FROM planner.health_edge_cursor").fetchone()
        assert cursor is not None
        started, checked = cursor
        due = conn.execute(
            "INSERT INTO planner.health_edge_probe (slot, sent_at) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING slot",
            (_slot(now), now),
        ).fetchone()
        return started, checked or started, bool(due)


def _receipt(now: datetime, observation: str) -> None:
    with db.session() as conn:
        conn.execute(
            "UPDATE planner.health_edge_probe SET observation = %s WHERE slot = %s",
            (observation, _slot(now)),
        )


def _boundary(conn: psycopg.Connection, now: datetime, previous: dict[str, Any] | None) -> dict[str, Any]:
    """Start again after a missed probe. Late matches can restore the earlier uninterrupted history."""
    probes = conn.execute(
        """SELECT p.slot, p.sent_at, p.observation, r.occurred_at FROM planner.health_edge_probe p
           LEFT JOIN planner.health_edge_record r ON r.measured AND r.identity = p.observation
             AND r.matched AND NOT r.failed AND r.facts->>'probe' = 'true' AND r.facts->>'status' = '200'
             AND r.occurred_at BETWEEN p.sent_at - interval '1 second' AND p.sent_at + interval '2 minutes'
           ORDER BY p.slot"""
    ).fetchall()
    matched: list[datetime] = []
    missing = False
    expected = probes[0][0]
    deadline = now + 2 * MINUTE
    for slot, sent, observation, at in probes:
        if slot != expected:
            matched.clear()
            missing = True
        expected = slot + _PERIOD
        if at is not None:
            matched.append(at)
        elif observation and now < sent + ALLOWANCE:
            deadline = min(deadline, sent + ALLOWANCE)
            break
        else:
            matched.clear()
            missing = True

    # A response start may be an open stream. A completed platform request has no such excuse.
    # Keep looking for late matches, but a fresh pair after the loss can start a new coverage window.
    latest = conn.execute(
        """SELECT max(received_at) FROM planner.health_edge_record WHERE NOT matched AND
           (conflict OR (NOT measured AND (facts->>'probe' <> 'true' OR occurred_at <= %s))
            OR (measured AND occurred_at < %s))""",
        (now - ALLOWANCE, now - RECONCILE),
    ).fetchone()
    assert latest is not None
    gap = latest[0]
    if gap:
        matched = [at for at in matched if at > gap]
        missing = True
    since = floor(matched[0]) if matched else floor(now)
    if matched and since < matched[0]:
        since += MINUTE
    # Raw probe IDs age out before the oldest minute in the settled week. Preserve their proof only
    # when the two reads overlap and there has been no break in the chain.
    if previous and previous["complete"] and not missing and matched:
        if matched[0] <= datetime.fromisoformat(previous["provisional"]):
            since = min(since, datetime.fromisoformat(previous["since"]))
    recent = floor(matched[-1]) if len(matched) >= 2 else None
    settled = None
    for at in matched[1:]:
        due = floor(at) + RECONCILE
        if due > now:
            # Reconciliation is due on the first minute pass after the full delivery allowance.
            deadline = min(deadline, due + MINUTE)
            break
        settled = floor(at)
    complete = True if settled else False if missing else None
    return {
        "checked": now.isoformat(),
        "since": since.isoformat(),
        "provisional": recent.isoformat() if recent else None,
        "settled": settled.isoformat() if settled else None,
        "valid_until": deadline.isoformat(),
        "complete": complete,
    }


def _save(rows: list[dict[str, Any]], now: datetime) -> None:
    """Advance both clocks only with a complete read of both feeds. Older readers cannot overwrite newer ones."""
    with db.session() as conn:
        cursor = conn.execute("SELECT checked, windows, boundary FROM planner.health_edge_cursor FOR UPDATE").fetchone()
        assert cursor is not None
        checked, previous, last = cursor
        if checked and checked >= now:
            return
        conn.execute("DELETE FROM planner.health_edge_record WHERE occurred_at < %s", (now - WEEK,))
        conn.execute("DELETE FROM planner.health_edge_probe WHERE sent_at < %s", (now - WEEK,))
        conn.execute(
            "DELETE FROM planner.health_edge_minute WHERE minute < %s", (floor(now - WEEK - RECONCILE - _PERIOD),)
        )
        edge_minutes.record(conn, rows, now)
        windows = edge_minutes.windows(conn, now - WEEK)
        edge_minutes.revise(conn, floor(now), previous, windows)
        boundary = _boundary(conn, now, last)
        edge_minutes.queue(conn, "health_edge_coverage", boundary, now.isoformat())
        conn.execute(
            "UPDATE planner.health_edge_cursor SET checked = %s, windows = %s, boundary = %s",
            (now, Jsonb(windows), Jsonb(boundary)),
        )


def _failed(now: datetime, excluded: bool) -> None:
    with db.session() as conn:
        conn.execute("UPDATE planner.health_edge_cursor SET failed_at = greatest(failed_at, %s)", (now,))
        if excluded:
            # No amount of re-reading can prove both feeds did not lose the same request.
            conn.execute("UPDATE planner.health_edge_probe SET observation = NULL WHERE slot = %s", (_slot(now),))


def _deliver(events: Any) -> None:
    """Send each revision before its boundary. No database transaction waits on the event service."""
    while True:
        with db.session() as conn:
            batch = conn.execute("SELECT id, event FROM planner.health_edge_pending ORDER BY id LIMIT 100").fetchall()
        if not batch:
            return
        positions = events.append([event for _, event in batch])
        if not isinstance(positions, list) or len(positions) != len(batch):
            raise errors.OutsideError("The event service did not confirm every edge record.")
        with db.session() as conn:
            conn.execute("DELETE FROM planner.health_edge_pending WHERE id = ANY(%s)", ([i for i, _ in batch],))
            conn.execute(
                "UPDATE planner.health_edge_cursor SET failed_at = NULL WHERE failed_at < checked "
                "AND NOT EXISTS (SELECT FROM planner.health_edge_pending)"
            )


async def collect(events: Any) -> None:
    """Run once per minute in the planner, even when no one uses the edge."""
    if not environment.MH_PROJECT().strip():
        return  # Local stacks have no Cloud Run edge.
    now = datetime.now(UTC)
    started, checked, due = await asyncio.to_thread(_begin, now)
    try:
        if due and (observation := await edge_logs.probe()):
            await asyncio.to_thread(_receipt, now, observation)
        try:
            rows = await edge_logs.records(started, checked, now)
        except remote.Refused as error:
            # A rejected filter or credential can appear in the response body.
            raise errors.OutsideError(f"Google Cloud refused the request for edge logs ({error.status}).") from None
        await asyncio.to_thread(_save, rows, now)
        await asyncio.to_thread(_deliver, events)
    except Exception as error:
        await asyncio.to_thread(_failed, now, isinstance(error, edge_logs.Excluded))
        raise


def _state(conn: psycopg.Connection, now: datetime) -> tuple[dict[str, Any], list[list[str]], bool | None]:
    row = conn.execute(
        """SELECT started, checked, failed_at, boundary, windows, EXISTS (SELECT FROM planner.health_edge_pending)
           FROM planner.health_edge_cursor"""
    ).fetchone()
    if not row:
        return {}, [], None
    started, checked, failed, boundary, windows, pending = row
    if not boundary:
        return {}, [], False if failed or now >= started + ALLOWANCE else None
    # The decision pass can run between saving a complete measurement and its first acknowledgement.
    # A delivery still in progress is not a gap. After a failed delivery, wait for the queue to drain.
    invalid = (
        checked > now
        or (failed and (failed >= checked or pending))
        or now >= datetime.fromisoformat(boundary["valid_until"])
        or windows != edge_minutes.windows(conn, checked - WEEK)
    )
    return boundary, windows, False if invalid else boundary["complete"]


def coverage(conn: psycopg.Connection, now: datetime) -> bool | None:
    """True includes covered idle time. None means the first pair of probes is still settling."""
    return _state(conn, now)[2]


def reconciled(conn: psycopg.Connection, now: datetime) -> dict[str, Any] | None:
    """A switch needs a published boundary that the retained probe receipts still support."""
    boundary, _, complete = _state(conn, now)
    if complete is not True:
        return None
    checked = datetime.fromisoformat(boundary["checked"])
    ready = conn.execute(
        "SELECT FROM planner.health_edge_cursor WHERE checked = %s "
        "AND NOT EXISTS (SELECT FROM planner.health_edge_pending) AND EXISTS (SELECT FROM planner.health_edge_probe)",
        (checked,),
    ).fetchone()
    if ready is None or _boundary(conn, checked, boundary) != boundary:
        return None
    return boundary


def console(conn: psycopg.Connection, now: datetime) -> tuple[report_feed.Coverage, list[report_feed.Report]]:
    """Use request coverage, not a process heartbeat. The event and stdout copies share one operation."""
    boundary, _, complete = _state(conn, now)
    if not boundary.get("provisional"):
        return report_feed.Coverage(now, now, now, False), []
    since = datetime.fromisoformat(boundary["since"])
    end = datetime.fromisoformat(boundary["provisional"])
    settled = datetime.fromisoformat(boundary["settled"]) if boundary["settled"] else since
    # The signal rule takes inclusive times. The request log covers half-open minutes.
    span = report_feed.Coverage(
        since,
        max(since, end - timedelta.resolution),
        datetime.fromisoformat(boundary["valid_until"]),
        complete is True,
        max(since, settled - timedelta.resolution),
    )
    rows = conn.execute(
        "SELECT identity, occurred_at, facts->'errors' FROM planner.health_edge_record "
        "WHERE measured AND NOT conflict AND facts ? 'errors' AND occurred_at >= %s AND occurred_at <= %s "
        "ORDER BY occurred_at, identity",
        (since, now),
    )
    return span, [
        report_feed.Report(f"console:{signature}", signature, "console", rules.DEFECT, at, str(UUID(identity)), None)
        for identity, at, signatures in rows
        for signature in signatures
    ]


def availability(conn: psycopg.Connection, now: datetime) -> dict[str, tuple[policy.Occurrence, ...]]:
    """One operation per failed GET for the defect rule. Use the route's own boundaries and deadline from read."""
    boundary, windows, _ = _state(conn, now)
    if not boundary.get("provisional"):
        return {}
    excluded = edge_minutes.unpack(windows)
    rows = conn.execute(
        """SELECT facts->>'route', occurred_at, identity FROM planner.health_edge_record
           WHERE measured AND failed AND facts->>'route' <> %s AND occurred_at >= %s AND occurred_at < %s
           ORDER BY occurred_at, facts->>'source', (facts->>'sequence')::bigint""",
        (slow.OTHER, boundary["since"], boundary["provisional"]),
    )
    failures: dict[str, list[policy.Occurrence]] = defaultdict(list)
    for route, at, observation in rows:
        if not any(w.start <= at <= w.end for w in excluded):
            failures[route].append(policy.Occurrence(at, observation))
    return {route: tuple(items) for route, items in failures.items()}


def read(
    conn: psycopg.Connection, now: datetime, *, retained: tuple[str, ...] = ()
) -> dict[str, tuple[policy.RouteEvidence, policy.RouteEvidence]]:
    """Give each clock its own seven days. Never credit missing coverage or pooled overflow to a route."""
    boundary, windows, complete = _state(conn, now)
    if not boundary:
        return {}
    since = datetime.fromisoformat(boundary["since"])
    deadline = datetime.fromisoformat(boundary["valid_until"]) if complete is not False else now
    excluded = edge_minutes.unpack(windows)
    rows = conn.execute(
        "SELECT minute, route, totals FROM planner.health_edge_minute WHERE route <> %s ORDER BY minute",
        (slow.OTHER,),
    )
    # A route can lose its last raw minute during an outage. Keep evaluating it on covered idle time.
    groups: dict[str, list[latency.Minute]] = defaultdict(list, {route: [] for route in retained})
    for minute, route, totals in rows:
        groups[route].append(edge_minutes.minute(minute, route, totals))
    result = {}
    window = policy.LatencyPolicy().window
    for route, minutes in groups.items():
        pair = []
        for clock in ("provisional", "settled"):
            end = datetime.fromisoformat(boundary[clock]) if boundary[clock] else since
            start = max(since, end - WEEK)
            sample = tuple(m for m in minutes if start <= m.start < end)
            available = None
            if complete is not False and boundary[clock]:
                available = not any(m.failures and m.start >= end - window for m in sample)
                if clock == "provisional" and any(m.start >= end and (m.slow or m.failures) for m in minutes):
                    # A newer failure cannot promote until the next probe, but already vetoes an all-clear.
                    available = None
            pair.append(
                policy.RouteEvidence(sample, start, end, deadline, clock == "settled", available, excluded=excluded)
            )
        result[route] = pair[0], pair[1]
    return result
