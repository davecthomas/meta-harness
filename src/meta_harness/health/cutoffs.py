"""Proof of what each reader actually saw, taken in the same snapshot as the cleanup."""

from datetime import UTC, datetime, timedelta
from itertools import zip_longest
from typing import Any

import psycopg
from pydantic_core import to_jsonable_python

from meta_harness import problems
from meta_harness.events import health_sources, problem
from meta_harness.health import (
    decision_store,
    deploys,
    edge_collection,
    edge_logs,
    impact_feed,
    reading,
    report_feed,
    scheduled,
    service,
    setup_feed,
    store,
)

_LEGACY = "The old Health log is missing reports. Check the planner before switching."
_REPORTS = "Some service reports are missing or out of date. Check System health before switching."
_DEPLOYS = "The deploy records disagree with the event log. Check the deploy history before switching."
_EDGE = "The edge measurements are incomplete. Wait for the planner to check them again."


def _deploys(conn: psycopg.Connection, cursor: int, now: datetime) -> bool:
    """Rebuild retained starts and ends. A later deploy cannot vouch for a skipped start or end."""
    since = now - store.WEEK - deploys.LONGEST
    starts: dict[str, tuple[str, datetime]] = {}
    ends: dict[str, tuple[datetime, str]] = {}
    for page in health_sources.pages(conn, deploys.EVENT, since, deploys.PAGE):
        for event in page:
            sent, payload = event["time_utc"], event["payload"]
            if sent > now - reading.SETTLED:
                if event["position"] <= cursor:
                    return False
                continue
            if event["position"] > cursor or event["schema_version"] != 1:
                return False
            key = payload["deploy_id"]
            if payload["state"] == deploys.STARTED:
                starts.setdefault(key, (payload["commit"], deploys.started(payload, sent)))
            elif key in starts or sent >= now - store.WEEK:
                ends.setdefault(key, (sent, payload.get("outcome", "")))
    stored = {
        key: (commit, start, end, outcome)
        for key, commit, start, end, outcome in conn.execute(
            "SELECT deploy_id, commit, started_at, ended_at, outcome FROM planner.health_deploy WHERE started_at >= %s",
            (since,),
        )
    }
    return ends.keys() <= starts.keys() and stored == {
        key: (*start, *ends.get(key, (None, None))) for key, start in starts.items() if start[1] >= since
    }


def _problems(conn: psycopg.Connection, legacy: int, reports: int, checked: datetime, now: datetime) -> str:
    """A retry can have another position. Match a batch by its observation and its actual sighting."""
    since = now - store.WEEK
    for page in health_sources.pages(conn, problem.EVENT, since, store.PAGE):
        ids = [e["payload"]["observation_id"] for e in page if e["schema_version"] == problem.VERSION]
        observations = {
            str(identity): (source, first, last, position)
            for identity, source, first, last, position in conn.execute(
                "SELECT observation_id, source_id, first_at, last_at, position FROM planner.health_observation "
                "WHERE observation_id = ANY(%s::uuid[]) AND received_at <= %s AND position <= %s",
                (ids, now, legacy),
            )
        }
        positions = [e["position"] for e in page] + [row[-1] for row in observations.values()]
        sightings = dict(
            conn.execute(
                "SELECT position, at FROM planner.health_sighting WHERE position = ANY(%s)",
                (positions + [-p for p in positions],),
            )
        )
        received = {
            str(identity): (source, first, last, count, position)
            for identity, source, first, last, count, position in conn.execute(
                "SELECT observation_id, source_id, first_at, last_at, occurrences, position FROM planner.health_report "
                "WHERE observation_id = ANY(%s::uuid[]) AND received_at <= %s AND position <= %s",
                (ids, checked, reports),
            )
        }
        claimed = health_sources.observations(conn, [row[-1] for row in (*observations.values(), *received.values())])
        if any(claimed.get(row[-1]) != key for key, row in observations.items()):
            return _LEGACY
        if any(claimed.get(row[-1]) != key for key, row in received.items()):
            return _REPORTS
        for event in page:
            sent, position, payload = event["time_utc"], event["position"], event["payload"]
            if sent > now - reading.SETTLED:
                if position <= max(legacy, reports):
                    return _REPORTS
                continue
            times = problem.observed(event, sent)
            if times is None or position > legacy:
                return _LEGACY
            first, last = times
            if event["schema_version"] == problem.VERSION:
                identity, source = payload["observation_id"], event["source"]
                if sent > since and source in (*report_feed.SOURCES, "console"):
                    if position > reports or received.get(identity, ())[:4] != (source, first, last, payload["count"]):
                        return _REPORTS
                if last < since:
                    continue
                receipt = observations.get(identity)
                if not receipt or receipt[:3] != (source, first, last):
                    return _LEGACY
                position = receipt[-1]
                if payload["count"] > 1 and first >= since and sightings.get(-position) != first:
                    return _LEGACY
            if last >= since and payload.get("mark") != problems.PERSON and sightings.get(position) != last:
                return _LEGACY
    return ""


def _intervals(conn: psycopg.Connection, cursor: int, checked: datetime, now: datetime) -> dict[str, int] | None:
    """Check the retained lists themselves, even when a newer list restored a source's coverage."""
    since = now - store.WEEK
    sequences: dict[str, int] = {}
    seen = 0
    for page in health_sources.pages(conn, problem.INTERVAL, since, store.PAGE):
        receipts = {
            position: (source, str(process), start, end, list(map(str, ids)), incomplete, stopped, sent)
            for position, source, process, start, end, ids, incomplete, stopped, sent in conn.execute(
                "SELECT position, source_id, process_id, since, through, observations, incomplete, stopped, reported_at "
                "FROM planner.health_report_interval WHERE position = ANY(%s) AND received_at <= %s",
                ([e["position"] for e in page], checked),
            )
        }
        for event in page:
            position, source, sent = event["position"], event["source"], event["time_utc"]
            if source not in report_feed.SOURCES:
                continue
            if sent > checked - reading.SETTLED and position > cursor:
                continue
            if position > cursor or sent > checked - reading.SETTLED or event["schema_version"] != 1:
                return None
            payload = event["payload"]
            end = datetime.fromisoformat(payload["through"])
            if end <= since:
                continue
            if receipts.get(position) != (
                source,
                payload["process_id"],
                datetime.fromisoformat(payload["since"]),
                end,
                payload["observations"],
                payload["incomplete"],
                payload["stopped"],
                sent,
            ):
                return None
            sequences[source] = position
            seen += 1
    total = conn.execute(
        "SELECT count(*) FROM planner.health_report_interval WHERE through > %s AND received_at <= %s",
        (since, checked),
    ).fetchone()
    if total != (seen,) or sequences.keys() != set(report_feed.SOURCES):
        return None
    return sequences


def _edge(conn: psycopg.Connection, now: datetime) -> dict[str, Any] | None:
    """Reconcile the latest revision of every minute, including those of a now idle route."""
    boundary = edge_collection.reconciled(conn, now)
    if not boundary:
        return None
    published = health_sources.edge_boundary(conn, datetime.fromisoformat(boundary["checked"]))
    if not published or boundary != published[1]:
        return None
    since, settled = datetime.fromisoformat(boundary["since"]), datetime.fromisoformat(boundary["settled"])
    floor = max(since, settled - edge_logs.WEEK)
    minute_position = 0
    with conn.cursor(name="local_minutes") as cur:
        cur.execute(
            "SELECT minute, route, revision, totals FROM planner.health_edge_minute WHERE minute >= %s "
            "ORDER BY minute, route",
            (floor,),
        )
        for local, event in zip_longest(cur, health_sources.minutes(conn, floor)):
            if not local or not event or event[0] >= published[0]:
                return None
            if (local[0].astimezone(UTC).isoformat(), *local[1:]) != event[1:]:
                return None
            if local[0] < settled:
                minute_position = max(minute_position, event[0])
    return dict(boundary, position=published[0], settled_minute_position=minute_position)


def _setup(conn: psycopg.Connection, now: datetime) -> dict[str, Any] | None:
    """A receipt for a previous report cannot clear a setting that is failing again."""
    receipts = {
        source: (position, at, facts)
        for source, position, at, facts in conn.execute(
            "SELECT DISTINCT ON (source) source, position, checked_at, facts FROM planner.health_setup "
            "WHERE checked_at <= %s ORDER BY source, checked_at DESC, position DESC",
            (now,),
        )
    }
    reports = health_sources.settings(conn, report_feed.SOURCES)
    if len(reports) != len(report_feed.SOURCES):
        return None
    for source, position, at, version, payload in reports:
        if (
            version != 1
            or source != payload.get("service")
            or not at <= now < at + timedelta(seconds=setup_feed.SECONDS) + setup_feed.TIMEOUT
        ):
            return None
        names = [entry["setting"] for entry in payload["defaulted"]]
        if not all(names) or receipts.get(source) != (position, at, names):
            return None
    return {source: {"position": position, "at": at} for source, (position, at, _) in receipts.items()}


def check(conn: psycopg.Connection, inputs: service.Inputs, now: datetime) -> tuple[dict[str, Any], str]:
    """Record the source clocks and refuse a switch across a gap, without advancing any reader."""
    row = conn.execute(
        "SELECT c.position, c.deploy_position, r.position, r.revisit, c.read_through, r.checked_at, r.caught_up "
        "FROM planner.health_cursor c CROSS JOIN planner.health_report_reader r WHERE c.id=1"
    ).fetchone()
    if not row:
        return {}, _REPORTS
    legacy, deploy, reports, revisit, through, checked, caught_up = row
    positions = health_sources.positions(conn, list(row[:4]))
    if legacy and positions.get(legacy) != problem.EVENT:
        return {}, _LEGACY
    if deploy and positions.get(deploy) != deploys.EVENT:
        return {}, _DEPLOYS
    if revisit > reports or any(
        p and positions.get(p) not in (problem.EVENT, problem.INTERVAL) for p in (reports, revisit)
    ):
        return {}, _REPORTS
    clock = store.read_through(conn)
    if not clock or clock < now - report_feed.LAG or through > now - reading.SETTLED:
        return {}, _LEGACY
    if not checked or not caught_up or not now - report_feed.LAG <= checked <= now:
        return {}, _REPORTS
    spans = report_feed.coverage(conn, now)
    if not all(span.complete for span in spans.values()) or inputs.reader_at != min(s.end for s in spans.values()):
        return {}, _REPORTS
    with conn.transaction():
        if not _deploys(conn, deploy, now):
            return {}, _DEPLOYS
        if refusal := _problems(conn, legacy, reports, checked, now):
            return {}, refusal
        sequences = _intervals(conn, reports, checked, now)
        if not sequences:
            return {}, _REPORTS
        edge = _edge(conn, now)
        if not edge:
            return {}, _EDGE
    impact, blocks = decision_store.owner(conn, impact_feed.SOURCE, now)
    if not impact or {b.task_id: b for b in impact_feed.current(conn)} != {
        b.task_id: b for b in impact_feed.BLOCKS.validate_python(blocks)
    }:
        return {}, "Wait for the task service to confirm which tasks are blocked."
    setup = _setup(conn, now)
    if setup is None:
        return {}, "Wait for System health to check the latest settings reports."
    return to_jsonable_python(
        {
            "evaluated_at": now,
            "legacy": clock,
            "reports": inputs.reader_at,
            "checked_at": checked,
            "positions": row[:4],
            "services": {name: {"position": sequences[name], "through": span.end} for name, span in spans.items()},
            "edge": edge,
            "impact": {"at": impact, "revisions": {b["task_id"]: b["revision"] for b in blocks}},
            "checks": {f"{c.service}:{c.name}": c.last_run for c in scheduled.coverage(conn)},
            "setup": setup,
            "signals": {key: signal.evidence.end for key, signal in inputs.signals.items()},
            "routes": {route: settled.end for route, (_, settled) in inputs.routes.items()},
        }
    ), ""
