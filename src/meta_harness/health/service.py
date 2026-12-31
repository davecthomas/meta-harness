"""One planner pass for deadlines and evidence. It reads local snapshots, never remote systems.

The comparison and live paths have the same input and decision. After rollback only safety
changes remain live here. No evaluation calls a model, edits an issue or starts work.
"""

import asyncio
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from pydantic_core import to_jsonable_python

from meta_harness import db, passes
from meta_harness.health import (
    continuity,
    decision_store,
    decisions,
    delivery,
    filing,
    impact_feed,
    policy,
    reading,
    route_decisions,
    rules,
    settings,
    store,
)
from meta_harness.health.decisions import GENERATION, MINUTE, Record


@dataclass(frozen=True)
class Signal:
    source: str
    evidence: "policy.SignalEvidence"
    signature: str = ""
    fix_at: str | None = None


@dataclass(frozen=True)
class Inputs:
    signals: dict[str, Signal]
    rows: dict[str, dict[str, Any]]
    reader_at: datetime | None
    delivery_ok: bool
    complete: bool
    routes: dict[str, tuple[policy.RouteEvidence, policy.RouteEvidence]] = field(default_factory=dict)
    route_signatures: dict[str, str] = field(default_factory=dict)
    route_warnings: dict[str, datetime] = field(default_factory=dict)
    source_spans: continuity.Sources = field(default_factory=continuity.Sources)


def _signal(
    key: str, signal: Signal, prior: Record | None, row: dict[str, Any], lines: rules.Lines, mode: str, now: datetime
) -> Record | None:
    evidence = signal.evidence
    previous = prior.decision if prior else None
    answer = policy.decide(evidence, previous, lines, now)
    if answer is None:
        return None
    deadline = evidence.valid_until
    if evidence.blocked:
        # Source loss cannot erase a fresh owner-confirmed block.
        deadline = now + MINUTE
    confirmed = now < evidence.valid_until and (evidence.kind != rules.SETUP or evidence.passed is False)
    settled = None
    if evidence.quiet_through and evidence.kind == rules.DEFECT:
        # The request log can show a fault before the platform has confirmed the response.
        boundary = min(evidence.end, evidence.quiet_through)
        settled = policy.decide(replace(evidence, end=boundary), prior.settled if prior else None, lines, now)
        confirmed = bool(
            confirmed
            and settled
            and settled.status == "active"
            and settled.priority == answer.priority
            and settled.reset == answer.reset
            and settled.reason != "repeat"
        )
    return decisions.result(
        key,
        signal.source,
        evidence.kind,
        answer,
        prior,
        now,
        deadline,
        row=row,
        filing=mode,
        signature=signal.signature,
        fix_at=signal.fix_at,
        blocked=evidence.blocked,
        settled=settled,
        confirmed=confirmed,
    )


def _missing(prior: Record, now: datetime) -> Record:
    """Absence from a read cannot establish recovery or permit a new action."""
    if prior.decision.status == "expired":
        return prior
    last = prior.decision.last_known if prior.decision.status == "unknown" else prior.decision
    unknown = policy.Decision(prior.decision.version, "unknown", "coverage", prior.decision.end, last_known=last)
    return replace(prior, decision=unknown, step=decisions.Step(), evaluated_at=now, valid_until=now + MINUTE)


def evaluate(
    inputs: Inputs,
    previous: dict[str, Record],
    lines: rules.Lines,
    mode: str,
    now: datetime,
    limits: policy.LatencyPolicy = policy.LatencyPolicy(),
) -> list[Record]:
    """Replay one consistent snapshot. Live and comparison rows never share a prior episode."""
    results: dict[str, Record] = {}
    for key, signal in inputs.signals.items():
        row = inputs.rows.get(signal.signature, {})
        result = _signal(key, signal, previous.get(key), row, lines, mode, now)
        if result:
            results[key] = result
    for route, (recent, settled) in inputs.routes.items():
        key = f"GET {route}"
        prior = previous.get(key)
        signature = inputs.route_signatures.get(route, "")
        row = inputs.rows.get(signature, {})
        warning = reading.at({"time_utc": row.get("last_seen")})
        if summary := inputs.route_warnings.get(route):
            warning = max(summary, warning or summary)
        answer, confirmed, eligible = route_decisions.evaluate(recent, settled, prior, now, limits, warning=warning)
        if not answer:
            continue
        results[key] = decisions.result(
            key,
            "edge",
            "latency",
            answer,
            prior,
            now,
            min(recent.valid_until, settled.valid_until),
            row=row,
            filing=mode,
            signature=signature,
            settled=confirmed,
            confirmed=eligible,
        )
    for key in previous.keys() - results.keys():
        results[key] = _missing(previous[key], now)
    return decisions.grouped(results, previous)


def replay_inputs(record: Record, inputs: Inputs, lines: rules.Lines, mode: str) -> dict[str, Any]:
    """Retain rule inputs, not message text, code, logs or a second copy of every edge request."""
    signal = inputs.signals.get(record.key)
    if signal:
        facts = to_jsonable_python(signal.evidence)
    else:
        pair = inputs.routes.get(record.key.removeprefix("GET "))
        facts = [
            {
                "since": item.since,
                "end": item.end,
                "valid_until": item.valid_until,
                "available": item.available,
                "settled": item.settled,
                "fixed_at": item.fixed_at,
                "excluded": item.excluded,
            }
            for item in pair or ()
        ]
    return to_jsonable_python({"facts": facts, "lines": lines, "filing": mode})


def covered(inputs: Inputs, records: list[Record], now: datetime) -> bool:
    """Neither a replay nor a live pass can advance across a gap in the evidence."""
    return (
        inputs.complete
        and inputs.source_spans.continuous
        and inputs.delivery_ok
        and inputs.reader_at is not None
        and now - timedelta(minutes=5) <= inputs.reader_at <= now
        and all(item.decision.status != "unknown" for item in records)
    )


def commit(
    conn: psycopg.Connection,
    generation: decision_store.Generation,
    inputs: Inputs,
    previous: dict[str, Record],
    lines: rules.Lines,
    mode: str,
    now: datetime,
) -> None:
    """Commit the whole comparison under the generation lock. Never advance past a missing owner or feed."""
    from meta_harness.health import comparison, fix_feed, trial

    records = evaluate(inputs, previous, lines, mode, now)
    for record in records:
        prior = previous.get(record.key)
        if record == prior:
            continue
        decision_store.save(
            conn,
            record,
            replay_inputs(record, inputs, lines, mode),
            prior,
            live=generation.live == GENERATION,
            safety_only=generation.rolled_back,
        )
    complete = covered(inputs, records, now)
    fix_feed.observe(conn, inputs, records, now)
    if generation.live == "legacy":
        continuity.save(conn, inputs.source_spans)
        comparison.observe(conn, inputs, records, previous, now, complete, mode=mode)
    decision_store.finish(
        conn, now, inputs.reader_at, inputs.delivery_ok, complete, trial_policy=trial.version(lines, mode)
    )


def turn() -> None:
    """Recheck all decision deadlines independently of the goal, tracker and evidence collection passes."""
    from meta_harness.health import evidence

    config = settings.current()
    mode = filing.mode(config)
    with db.session(autocommit=True) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        conn.execute("SET LOCAL statement_timeout = '10s'")
        generation = decision_store.generation(conn, lock=True)
        now = datetime.now(UTC)
        if generation.completed_at and generation.completed_at >= now:
            return
        previous = decision_store.load(conn)
        rows = store.candidates(conn, now)
        inputs = evidence.gather(conn, now, previous, rows)
        commit(conn, generation, inputs, previous, config.lines, mode, now)


def _status() -> decision_store.Generation:
    with db.session() as conn:
        return decision_store.generation(conn)


async def _indicators() -> None:
    """A timer independent of the decision pass must still report a stalled pass."""
    from meta_harness.health import telemetry

    current = await asyncio.to_thread(_status)
    await asyncio.to_thread(
        telemetry.publish,
        pass_at=current.completed_at,
        reader_at=current.reader_at,
        delivery_ok=current.delivery_ok,
        now=datetime.now(UTC),
    )


def start(tasks: Any, events: Any, apps: Any) -> list[asyncio.Task[Any]]:
    """Keep slow sources off the deadline pass. Only the leader starts the comparison."""
    from meta_harness.health import edge_collection, fix_feed, report_feed, setup_feed

    return [
        passes.every(
            "health decisions",
            30,
            lambda woken: asyncio.to_thread(turn),
            on=("config_changed", "health_problem_changed", "health_problem_checked"),
        ),
        passes.every(
            "health changes",
            10,
            lambda: asyncio.to_thread(delivery.publish, events),
            why="A deadline can change a decision without any incoming event.",
        ),
        passes.every(
            "health release check",
            60,
            lambda woken: fix_feed.check_releases(datetime.now(UTC)),
            on=("deploy_window",),
        ),
        passes.every(
            "health task impact",
            45,
            lambda woken: asyncio.to_thread(impact_feed.collect, tasks),
            on=("task_impact_changed",),
        ),
        passes.every(
            "health permissions",
            setup_feed.SECONDS,
            lambda woken: setup_feed.collect(events, apps),
            on=("config_changed", "settings_checked"),
        ),
        passes.every(
            "health reports",
            45,
            lambda: report_feed.collect(events),
            why="A missing interval must be visible even if event delivery fails.",
        ),
        passes.every(
            "health traffic",
            60,
            lambda: edge_collection.collect(events),
            why="Cloud Run sends no planner event when its request logs arrive.",
        ),
        passes.every(
            "health indicators",
            60,
            _indicators,
            why="A stalled planner or event service cannot report its own failure.",
        ),
    ]
