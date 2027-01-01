"""Proof of what each reader actually saw, taken in the same snapshot as the cleanup."""

from datetime import datetime, timedelta
from typing import Any

import psycopg
from pydantic_core import to_jsonable_python

from meta_harness import problems
from meta_harness.events import health_sources, problem
from meta_harness.health import (
    decision_store,
    deploys,
    edge_collection,
    impact_feed,
    reading,
    report_feed,
    scheduled,
    service,
    store,
)

# How long ago the older method may have read the log last. It reads on a timer (`live health`), so a gap means a fault.
_LAG = timedelta(minutes=5)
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


def _setup(conn: psycopg.Connection, now: datetime) -> dict[str, Any] | None:
    """A receipt for a previous report cannot clear a setting that is failing again. A service's newest report
    stands until it sends another, so its age does not count."""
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
        if version != 1 or source != payload.get("service") or at > now:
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
    # An earlier release's reader also took problem.INTERVAL events, so its place can still be at one.
    if revisit > reports or any(
        p and positions.get(p) not in (problem.EVENT, problem.INTERVAL) for p in (reports, revisit)
    ):
        return {}, _REPORTS
    clock = store.read_through(conn)
    if not clock or clock < now - _LAG or through > now - reading.SETTLED:
        return {}, _LEGACY
    if not checked or not caught_up or checked > now:
        return {}, _REPORTS
    spans = report_feed.coverage(conn, now)
    if not all(span.complete for span in spans.values()) or inputs.reader_at != min(s.end for s in spans.values()):
        return {}, _REPORTS
    with conn.transaction():
        if not _deploys(conn, deploy, now):
            return {}, _DEPLOYS
        if refusal := _problems(conn, legacy, reports, checked, now):
            return {}, refusal
        edge = edge_collection.reconciled(conn, now)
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
            "services": {name: {"through": span.end} for name, span in spans.items()},
            "edge": edge,
            "impact": {"at": impact, "revisions": {b["task_id"]: b["revision"] for b in blocks}},
            "checks": {f"{c.service}:{c.name}": c.last_run for c in scheduled.coverage(conn)},
            "setup": setup,
            "signals": {key: signal.evidence.end for key, signal in inputs.signals.items()},
            "routes": {route: settled.end for route, (_, settled) in inputs.routes.items()},
        }
    ), ""
