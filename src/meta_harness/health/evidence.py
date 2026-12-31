"""Translate local receipts into the inputs for one System Health pass. No network calls."""

from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import psycopg

from meta_harness.edge import slow
from meta_harness.events import following, problem
from meta_harness.health import (
    continuity,
    decision_store,
    deploys,
    event_checks,
    impact_feed,
    legacy_sources,
    policy,
    reading,
    report_feed,
    rules,
    scheduled,
)
from meta_harness.health.decisions import MINUTE, STALL, Record
from meta_harness.health.service import Inputs, Signal

if TYPE_CHECKING:
    from meta_harness.health import setup_feed


def _monitor(source: str, now: datetime, good: bool) -> Signal:
    return Signal(
        source,
        policy.SignalEvidence(
            "monitoring",
            now,
            now,
            now + MINUTE,
            checked_at=now,
            passed=good,
        ),
    )


def _checks(
    checks: list[scheduled.Coverage], now: datetime, previous: dict[str, Record]
) -> tuple[dict[str, Signal], bool]:
    results: dict[str, Signal] = {}
    delivery_ok = False
    for check in checks:
        key = f"check:{check.service}:{check.name}"
        arrival = check.name == following.CHECK_NAME
        kind = "event" if arrival or check.name == event_checks.WATCH else "scheduled"
        missed = check.missed(now)
        # A service clock can run ahead of the planner. Quarantine only that source.
        future = any(at and at > now for at in (check.started_at, check.ended_at))
        if arrival and check.service == "planner":
            delivery_ok = check.passed is True and not missed and not future
        results[key] = Signal(
            check.service,
            policy.SignalEvidence(
                kind,
                now,
                min(check.started_at or now, now),
                now if future else check.deadline,
                checked_at=None if future else check.ended_at,
                passed=None if future else check.passed,
                streak=check.failures,
                missed=missed,
            ),
        )
        if missed or f"monitor:{key}" in previous:
            results[f"monitor:{key}"] = Signal(
                check.service,
                policy.SignalEvidence(
                    "monitoring",
                    now,
                    now,
                    now + MINUTE,
                    checked_at=now,
                    passed=not missed,
                    missed=missed,
                ),
            )
    return results, delivery_ok


def _retained(
    rows: dict[str, dict[str, Any]],
    reports: list[report_feed.Report],
    previous: dict[str, Record],
    coverage: dict[str, report_feed.Coverage],
) -> list[report_feed.Report]:
    """Keep a last sighting when the raw log is gone. It cannot prove a count or an independent failure."""
    known = {report.signature for report in reports} | {record.signature for record in previous.values()}
    retained = []
    for signature, row in rows.items():
        logger = row.get("logger") or ""
        if signature in known or slow.hourly(logger):
            continue
        last = reading.at({"time_utc": row.get("last_seen")})
        kind = row.get("kind")
        source = problem.source_id(row.get("service", ""))
        span = coverage.get(source)
        # A missing report inside the measured interval is a gap, not a new occurrence.
        if not last or kind not in rules.KINDS or not span or last >= span.since:
            continue
        place = row.get("fix_at") if kind == rules.SETUP else None
        key = report_feed.scope({**row, "signature": signature, "source_id": source}, kind, place)
        if key not in previous:
            retained.append(report_feed.Report(key, signature, source, kind, last, None, place))
    return retained


def _reports(
    reports: list["report_feed.Report"],
    coverage: dict[str, "report_feed.Coverage"],
    checks: dict["setup_feed.Target", "setup_feed.Result"],
    windows: tuple[deploys.Window, ...],
    now: datetime,
    previous: dict[str, Record],
    rows: dict[str, dict[str, Any]],
) -> dict[str, Signal]:
    by_key: dict[str, list[report_feed.Report]] = defaultdict(list)
    for report in reports + _retained(rows, reports, previous, coverage):
        by_key[report.key].append(report)
    signals: dict[str, Signal] = {}
    for source, span in coverage.items():
        if source == "console":
            continue  # The edge monitor covers the request-driven console.
        signals[f"monitor:{source}"] = _monitor(source, now, span.complete and span.valid_until > now)
    # A failing direct check can predate the first versioned log or outlive the raw seven-day history.
    by_scope = {target.key: result for target, result in checks.items()}
    checked_calls = {target.signature for target in checks}
    direct = {target.key: target for target, result in checks.items() if result.passed is not True}
    retained = {k for k, p in previous.items() if p.kind in rules.KINDS and (p.source in coverage or k in by_scope)}
    for key in by_key.keys() | retained | direct.keys():
        history = sorted(by_key[key], key=lambda r: r.at)
        if history:
            last = history[-1]
            signature, source, kind, place = last.signature, last.source, last.kind, last.fix_at
        elif key in previous:
            old = previous[key]
            signature, source, kind, place = old.signature, old.source, old.kind, old.fix_at
        else:
            target = direct[key]
            signature, source, kind, place = target.signature, target.source, rules.SETUP, target.place
        row = rows.get(signature, {})
        if (
            row.get("path") in (event_checks.CHANGES, event_checks.ARRIVAL)
            or row.get("logger") == "meta_harness.events.lost"
        ):
            # The matching run (or the loss receipt) owns this symptom, not the number of log lines.
            continue
        if row.get("kind_chosen") and row.get("kind") in rules.KINDS:
            kind = row["kind"]
        if kind not in rules.KINDS:
            continue
        span = coverage.get(source)
        end = min(now, span.end) if span else now
        deadline = span.valid_until if span and span.complete else now
        check = by_scope.get(key) if kind == rules.SETUP else None
        if kind == rules.SETUP and not check and signature in checked_calls:
            # A check exists for the call, but not for this service and place.
            deadline = now
        if check is not None:
            deadline = check.valid_until
            end = max(end, min(check.checked_at, now))
        if span and span.quiet_through and history and history[-1].at > end:
            # An error after the latest matched probe cannot open an episode yet or prove recovery.
            if key not in previous and history[0].at > end:
                continue
            deadline = now
        signals[key] = Signal(
            source,
            policy.SignalEvidence(
                kind,
                end,
                min(span.since, end) if span else end,
                deadline,
                failures=tuple(policy.Occurrence(r.at, r.operation) for r in history if r.at <= end),
                checked_at=check.checked_at if check else None,
                passed=check.passed if check else None,
                excluded=windows,
                quiet_through=span.quiet_through if span else None,
                fixed_at=reading.at({"time_utc": (row.get("fix") or {}).get("verified_at")}),
            ),
            signature,
            place,
        )
    return signals


def _losses(
    reports: list["report_feed.Report"],
    checks: list[scheduled.Coverage],
    rows: dict[str, dict[str, Any]],
    previous: dict[str, Record],
    now: datetime,
) -> dict[str, Signal]:
    """A client reports permanently dropped events once it can send again. Require a later successful probe too."""
    probes = {problem.source_id(c.service): c for c in checks if c.name == following.CHECK_NAME}
    losses: dict[str, tuple[datetime, str]] = {}
    for report in reports:
        if rows.get(report.signature, {}).get("logger") == "meta_harness.events.lost":
            last = losses.get(report.source)
            if not last or last[0] < report.at:
                losses[report.source] = report.at, report.signature
    for key, old in previous.items():
        if key.startswith("loss:") and old.decision.reason == "loss":
            failure = old.decision.last_failure or old.decision.end
            if old.source not in losses or losses[old.source][0] < failure:
                losses[old.source] = failure, old.signature
    result = {}
    for source, (lost, signature) in losses.items():
        probe = probes.get(source)
        checked = probe.ended_at if probe and probe.passed and not probe.missed(now) else None
        recovered = bool(checked and lost < checked <= now)
        result[f"loss:{source}"] = Signal(
            source,
            policy.SignalEvidence(
                "event",
                now,
                lost,
                now + MINUTE,
                failures=(policy.Occurrence(lost),),
                loss=not recovered,
                checked_at=checked if recovered else None,
                passed=recovered,
            ),
            signature,
        )
    return result


def _impact(
    signals: dict[str, Signal],
    blocks: list[impact_feed.Block],
    at: datetime | None,
    now: datetime,
    previous: dict[str, Record],
) -> None:
    """Only an owner snapshot can release a block. Link by operation scope, never a name in a message."""
    by_key: dict[str, list[impact_feed.Block]] = defaultdict(list)
    for block in blocks:
        by_key[block.key].append(block)
    signals["monitor:tasks:impact"] = _monitor(impact_feed.SOURCE, now, at is not None)
    for key in by_key.keys() | {k for k, row in previous.items() if row.blocked or row.kind == "impact"}:
        linked = signals.get(key)
        if at is None:
            # A successful settings or report read cannot certify release while the owner is unreachable.
            signals.pop(key, None)
            continue
        ids = tuple(sorted({b.task_id for b in by_key[key]}))
        if linked:
            evidence = linked.evidence
            affected: dict[str, set[str]] = defaultdict(set)
            for block in by_key[key]:
                if block.failure_id:
                    affected[block.failure_id].add(block.task_id)
            failures = tuple(
                replace(f, units=tuple(sorted(affected[f.operation]))) if f.operation in affected else f
                for f in evidence.failures
            )
            signals[key] = replace(linked, evidence=replace(evidence, blocked=ids, failures=failures))
        else:
            signals[key] = Signal(
                impact_feed.SOURCE,
                policy.SignalEvidence(
                    "impact",
                    now,
                    at,
                    at + STALL,
                    blocked=ids,
                    checked_at=at,
                    passed=not ids,
                ),
            )


def gather(
    conn: psycopg.Connection, now: datetime, previous: dict[str, Record], rows: dict[str, dict[str, Any]]
) -> Inputs:
    """Join the source boundaries, task snapshots and settings results visible in this transaction."""
    from meta_harness.health import edge_collection, setup_feed

    spans = report_feed.coverage(conn, now)
    windows = tuple(deploys.windows(conn, now - timedelta(days=7)))
    reports = report_feed.reports(conn, now)
    setup = setup_feed.read(conn, now, (*reports, *previous.values()))
    console, errors = edge_collection.console(conn, now)
    signals = _reports(reports + errors, {**spans, "console": console}, setup, windows, now, previous, rows)
    checks = scheduled.coverage(conn)
    scheduled_signals, delivery_ok = _checks(checks, now, previous)
    for row in rows.values():
        key = legacy_sources.check(row)
        if not key or key not in scheduled_signals:
            continue
        signal = scheduled_signals[key]
        at = reading.at({"time_utc": row.get("last_seen")})
        if at and at <= now:
            check = signal.evidence
            scheduled_signals[key] = replace(
                signal,
                evidence=replace(check, since=min(check.since, at), failures=(*check.failures, policy.Occurrence(at))),
            )
    signals.update(scheduled_signals)
    for key, at in scheduled.retired(conn).items():
        for name in (key, f"monitor:{key}"):
            if name in previous and name not in signals and at <= now:
                old = previous[name]
                signals[name] = Signal(
                    old.source, policy.SignalEvidence(old.kind, now, at, now + MINUTE, retired_at=at)
                )
    signals.update(_losses(reports, checks, rows, previous, now))
    at, blocks = decision_store.owner(conn, impact_feed.SOURCE, now)
    _impact(signals, impact_feed.BLOCKS.validate_python(blocks), at, now, previous)
    edge_ok = edge_collection.coverage(conn, now)
    if edge_ok is not None or "monitor:edge" in previous:
        signals["monitor:edge"] = _monitor("edge", now, edge_ok is True)
    retained = tuple(
        key.partition("GET ")[2]
        for key, item in previous.items()
        if key.startswith(("GET /", "availability:GET /")) and item.decision.status != "expired"
    )
    signatures = {
        "/" + name.removeprefix(slow.PAGES + "."): signature
        for signature, row in rows.items()
        if (name := row.get("logger") or "").startswith(slow.PAGES + ".")
    }
    warnings = legacy_sources.warnings(rows)
    routes = edge_collection.read(
        conn, now, retained=tuple(sorted(set(retained) | signatures.keys() | warnings.keys()))
    )
    unavailable = edge_collection.availability(conn, now)
    for route, (recent, settled) in routes.items():
        key = f"availability:GET {route}"
        if route in unavailable or key in previous:
            signals[key] = Signal(
                "edge",
                policy.SignalEvidence(
                    rules.DEFECT,
                    recent.end,
                    recent.since,
                    recent.valid_until,
                    failures=unavailable.get(route, ()),
                    excluded=recent.excluded,
                    quiet_through=settled.end if recent.available is not None else recent.since,
                ),
            )
    ready = (
        at is not None
        and edge_ok is True
        and bool(spans)
        and all(span.complete and span.valid_until > now for span in spans.values())
        and all(not check.missed(now) and check.passed is not None for check in checks)
    )
    return Inputs(
        signals,
        rows,
        min((span.end for span in spans.values()), default=None),
        delivery_ok,
        ready,
        routes,
        signatures,
        route_warnings=warnings,
        source_spans=continuity.check(conn, {**spans, "console": console}, now),
    )
