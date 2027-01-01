"""One planner pass decides each problem's state from what the feeds stored. It reads local snapshots, never remote
systems. It runs when a feed says that its evidence changed (feeds.py), and when time alone can change a decision.

The comparison and live paths have the same input and decision. After rollback only safety
changes remain live here. No evaluation calls a model, edits an issue or starts work.
"""

import asyncio
from bisect import bisect_left
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from pydantic_core import to_jsonable_python

from meta_harness import db, passes
from meta_harness.events import following
from meta_harness.health import (
    decision_store,
    decisions,
    delivery,
    feeds,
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

DECISIONS = "health decisions"
# How far ahead a decision is worked out, in minutes. No rule looks back further than a week, and a day of quiet ends
# the longest of them.
AHEAD = range(1, 8 * 24 * 60 + 1)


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

    def later(self, by: timedelta) -> "Inputs":
        """The same inputs once this time has passed and nothing new came."""
        return replace(
            self,
            signals={key: replace(s, evidence=s.evidence.later(by)) for key, s in self.signals.items()},
            routes={route: (recent.later(by), settled.later(by)) for route, (recent, settled) in self.routes.items()},
        )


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
        deadline = policy.NO_DEADLINE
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
    return replace(prior, decision=unknown, step=decisions.Step(), evaluated_at=now, valid_until=policy.NO_DEADLINE)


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


def covered(inputs: Inputs, records: list[Record]) -> bool:
    """Neither a replay nor a live pass can advance across a gap in the evidence."""
    return (
        inputs.complete
        and inputs.delivery_ok
        and inputs.reader_at is not None
        and all(item.decision.status != "unknown" for item in records)
    )


def aged(inputs: Inputs, records: list[Record], lines: rules.Lines, mode: str, now: datetime) -> datetime | None:
    """When an open decision changes with nothing new to read, such as a problem that stays quiet long enough, to the
    minute. None when none does.

    It asks the same rules what they say later, so no window is written down a second time. Without news a decision
    only moves on toward its end, so the first minute that differs is found by halving."""
    decided = {item.key: item for item in records if item.decision.status != "expired"}
    still = replace(
        inputs,
        signals={key: signal for key, signal in inputs.signals.items() if key in decided},
        routes={route: pair for route, pair in inputs.routes.items() if f"GET {route}" in decided},
    )

    def said(by: timedelta) -> list[tuple[str, tuple[Any, ...]]]:
        return [(r.key, r.selection()) for r in evaluate(still.later(by), decided, lines, mode, now + by)]

    today = said(timedelta())
    found = bisect_left(AHEAD, True, key=lambda minute: said(minute * MINUTE) != today)
    return now + AHEAD[found] * MINUTE if found < len(AHEAD) else None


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
    from meta_harness.health import comparison, fix_feed, report_feed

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
    complete = covered(inputs, records)
    clocks = fix_feed.observe(conn, inputs, records, now).values()
    if generation.live == "legacy":
        comparison.observe(conn, inputs, records, previous, now, complete, mode=mode)
    times = [
        aged(inputs, records, lines, mode, now),
        report_feed.next_reached(conn, now),
        *(signal.evidence.valid_until for signal in inputs.signals.values()),
        *(record.valid_until for record in records),
        *(now + clock.needs() for clock in clocks if clock.reason == "time"),
    ]
    next_at = min((at for at in times if at and now < at < policy.NO_DEADLINE), default=None)
    decision_store.finish(conn, now, inputs.reader_at, inputs.delivery_ok, complete, next_at)


def turn() -> None:
    """Decide every problem's state again, independently of the goal, tracker and evidence collection passes."""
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


async def decide(events: Any) -> None:
    """Decide again, then send what changed. Nothing is decided while the planner does not hear the event stream, since
    a change may not have come. Every reader says so meanwhile (Record.current)."""
    if following.hears():
        await asyncio.to_thread(turn)
    await passes.part("health changes", lambda: asyncio.to_thread(delivery.publish, events))


def until_next() -> float | None:
    """The seconds until time alone can change a decision, or None while only an event can. None also after a turn that
    failed, which the pass tries again by itself."""
    if passes.status(DECISIONS).failing:
        return None
    with db.session() as conn:
        at = decision_store.generation(conn).next_at
    return max(0.0, (at - datetime.now(UTC)).total_seconds()) if at else None


def _passed_at(completed: datetime | None, now: datetime) -> datetime | None:
    """Until when the decisions are up to date. A pass with nothing to do is not late. One is late while a turn of it
    does not end, and once a turn and the look that makes up for it have both failed."""
    known = passes.status(DECISIONS)
    if completed is None or known.failing > 1:
        return completed
    if known.last_started and (known.last_ended or 0.0) < known.last_started:
        return datetime.fromtimestamp(known.last_started, UTC)
    return now


def _indicators() -> None:
    """Report from a timer, so that a planner that stopped is noticed by its silence."""
    from meta_harness.health import report_feed, telemetry

    now = datetime.now(UTC)
    with db.session() as conn:
        completed = decision_store.generation(conn).completed_at
        read = report_feed.coverage(conn, now)["planner"]
    telemetry.publish(
        pass_at=_passed_at(completed, now),
        reader_at=read.end if read.checked_at else None,
        delivery_ok=following.hears(),
        now=now,
    )


async def _permissions(events: Any, apps: Any) -> None:
    """Collect the settings and permissions, and say so when an answer changed."""
    from meta_harness.health import setup_feed

    before = await asyncio.to_thread(_answers)
    try:
        await setup_feed.collect(events, apps)
    finally:
        # GitHub's answer is kept also when the settings reports could not be read.
        if await asyncio.to_thread(_answers) != before:
            feeds.changed(events, feeds.SETTINGS)


def _answers() -> dict[Any, Any]:
    """What each setting and permission check says now, and until when GitHub's answer counts."""
    from meta_harness.health import report_feed, setup_feed

    now = datetime.now(UTC)
    with db.session() as conn:
        known = (*report_feed.reports(conn, now), *decision_store.load(conn).values())
        return {
            target: (result.passed, result.checked_at) for target, result in setup_feed.read(conn, now, known).items()
        }


def start(tasks: Any, events: Any, apps: Any) -> list[asyncio.Task[Any]]:
    """Keep slow sources off the decision pass. Only the leader starts the comparison."""
    from meta_harness.health import edge_collection, fix_feed, report_feed, setup_feed

    return [
        passes.on(
            DECISIONS,
            lambda woken: decide(events),
            on=("config_changed", "health_problem_changed", "health_problem_checked", "health_evidence_changed"),
            # A problem that stays quiet, a dismissal that ends and a check that is late send no event.
            wait=until_next,
        ),
        passes.on(
            "health release check",
            lambda woken: fix_feed.check_releases(events, datetime.now(UTC)),
            on=(passes.On("health_evidence_changed", feeds.of_releases),),
        ),
        passes.on(
            "health task impact",
            lambda woken: asyncio.to_thread(impact_feed.collect, events, tasks),
            on=("task_impact_changed",),
        ),
        passes.on(
            "health permissions",
            lambda woken: _permissions(events, apps),
            on=("config_changed", "settings_checked", "health_problem_changed"),
            # Nothing tells Muxxy when GitHub grants a permission, so a missing one is checked again by time.
            wait=setup_feed.until_asked_again if apps is not None else None,
        ),
        passes.on(
            "health reports",
            lambda woken: report_feed.collect(events),
            on=("service_problem",),
            # The newest reports are left until they have settled, and no event says that they have.
            wait=report_feed.until_settled,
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
            lambda: asyncio.to_thread(_indicators),
            why="A stalled planner or event service cannot report its own failure.",
        ),
    ]
