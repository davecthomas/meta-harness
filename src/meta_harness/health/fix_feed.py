"""Feed the comparison clock from the decision pass. A checkpoint never changes a repair.

The store's deploy check proves the merge was present then. A later release with no
proof of ancestry cannot supply observations for that fix. A tracker link identifies
the work, not the version, a passing test or permission to act.
"""

from collections import Counter
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

import psycopg

from meta_harness.health import (
    authorization,
    decision_store,
    decisions,
    model_permission,
    policy,
    reading,
    report_feed,
    rules,
    store,
    verification_clock,
)
from meta_harness.health.verification_clock import Check, Clock, Evidence, Fix, Traffic

if TYPE_CHECKING:
    from meta_harness.health.service import Inputs


def _linked(conn: psycopg.Connection, item: decisions.Record, task: str, *, trial: bool) -> bool:
    """A task on a split part must belong to the same repair as the issue on the card."""
    if not item.issue or not task:
        return False
    link = conn.execute(
        "SELECT i.generation, i.scoped_key, i.policy_version, EXISTS ("
        "SELECT FROM planner.health_repair_task t JOIN planner.health_repair_issue part ON part.ref = ANY(t.refs) "
        "WHERE t.task_id = %s AND (part.generation, part.scoped_key, part.episode, part.policy_version) = "
        "(i.generation, i.scoped_key, i.episode, i.policy_version)) FROM planner.health_repair_issue i WHERE i.ref = %s",
        (task, item.issue),
    ).fetchone()
    # Legacy fixes predate the episode links. Compare an unambiguous one, never authorize it.
    if link is None:
        return (
            trial
            and not conn.execute("SELECT 1 FROM planner.health_repair_task WHERE task_id = %s", (task,)).fetchone()
        )
    return link == (decisions.GENERATION, item.key, item.decision.version, True)


def _deployment(facts: dict[str, Any], now: datetime) -> tuple[str, datetime] | None:
    merged = reading.at({"time_utc": facts.get("merged_at")})
    deployed = reading.at({"time_utc": facts.get("deployed_at")})
    if (
        not facts.get("sha")
        or not facts.get("deploy_check")
        or facts.get("assumed") is not False
        or facts.get("deploy_note")
        or not merged
        or not deployed
        or not merged <= deployed <= now
    ):
        return None
    return ":".join((facts["sha"], deployed.isoformat())), deployed


def _changed(conn: psycopg.Connection, sha: str, deployed: datetime, now: datetime) -> bool:
    """A different commit, failed update or rollback needs a new containment receipt."""
    return bool(
        conn.execute(
            "SELECT 1 FROM planner.health_deploy WHERE started_at > %s AND started_at <= %s "
            "AND (commit <> %s OR ended_at IS NULL OR coalesce(outcome, '') NOT IN ('updated', 'booted')) LIMIT 1",
            (deployed, now, sha),
        ).fetchone()
    )


def _checkpoint(conn: psycopg.Connection, key: str, deployment: str) -> Clock | None:
    row = conn.execute(
        "SELECT checkpoint FROM planner.health_verification WHERE generation = %s AND scoped_key = %s AND deployment = %s",
        (decisions.GENERATION, key, deployment),
    ).fetchone()
    return verification_clock._CLOCK.validate_python(row[0]) if row else None


def _signal(conn: psycopg.Connection, fix: Fix, facts: policy.SignalEvidence, now: datetime) -> Evidence:
    """Preserve failure IDs and actual check times. The assessment of the code is not a test."""
    # A legacy verification is neither a pass nor the comparison clock's reset.
    checks = [
        Check(fix.scoped_key, fix.deployment, f.at, False, f.operation)
        for f in policy._history(replace(facts, fixed_at=None))
    ]
    if facts.checked_at and facts.passed is not None:
        checks.append(Check(fix.scoped_key, fix.deployment, facts.checked_at, facts.passed))
    # A report can arrive before the source has accounted for every earlier observation.
    newer = conn.execute(
        "SELECT 1 FROM planner.health_report WHERE scoped_key = %s AND eligible AND last_at > %s "
        "AND last_at <= %s LIMIT 1",
        (fix.scoped_key, max(fix.deployed_at, facts.end), now),
    ).fetchone()
    return Evidence(
        facts.since,
        facts.end,
        now if facts.missed else facts.valid_until,
        checks=tuple(checks),
        history=tuple(c.at for c in checks if not c.passed),
        excluded=facts.excluded,
        blocked=bool(facts.blocked or facts.deployment_block),
        loss=facts.loss,
        provisional_failure=bool(newer)
        or any(f.at > facts.end for f in facts.failures)
        or bool(facts.passed is False and facts.checked_at and facts.checked_at > facts.end),
    )


def _route(fix: Fix, recent: policy.RouteEvidence, settled: policy.RouteEvidence, *, replay_history: bool) -> Evidence:
    """The edge names a path; decisions name the method too. Only reconciled traffic earns time."""
    path = fix.scoped_key.removeprefix("GET ")
    traffic = tuple(
        Traffic(fix.deployment, replace(m, key=fix.scoped_key))
        for m in settled.minutes
        if m.key in (path, fix.scoped_key) and m.version == fix.version
    )
    # Once the checkpoint has settled past the deploy, it owns the longest gap.
    earlier = tuple(t.minute for t in traffic if t.minute.start < fix.deployed_at) if replay_history else ()
    before = replace(settled, minutes=earlier, fixed_at=None)
    history = []
    prior = None
    for minute in earlier:
        end = minute.start + decisions.MINUTE
        if end >= fix.deployed_at or not (minute.slow or minute.failures):
            continue
        point = replace(before, end=end)
        prior = policy.decide(point, prior, policy.LatencyPolicy(), end)
        if minute.failures or (minute.slow and prior and (prior.slow_priority or prior.repeat == end)):
            history.append(end)
    return Evidence(
        settled.since,
        settled.end,
        min(recent.valid_until, settled.valid_until),
        minutes=traffic,
        history=tuple(history),
        excluded=settled.excluded,
        available=settled.available if settled.settled and recent.end >= settled.end else None,
        provisional_failure=recent.available is not True
        or any(m.start >= settled.end and (m.slow or m.failures) for m in recent.minutes),
    )


def _covered(inputs: "Inputs", item: decisions.Record, now: datetime) -> bool:
    """A fresh test does not cover a gap in the report stream or an unreadable task owner."""
    if not inputs.delivery_ok:
        return False
    owner = inputs.signals.get("monitor:tasks:impact")
    if owner is None and not inputs.complete:
        return False
    source = inputs.signals.get(f"monitor:{item.source}")
    if not source and item.source in report_feed.SOURCES and item.kind != "scheduled":
        if inputs.reader_at is None or not now - report_feed.LAG <= inputs.reader_at <= now:
            return False
    return all(
        monitor.evidence.passed is True and now < monitor.evidence.valid_until for monitor in (owner, source) if monitor
    )


def observe(
    conn: psycopg.Connection, inputs: "Inputs", records: list[decisions.Record], now: datetime
) -> dict[str, Clock]:
    """Record each deployed fix under the generation lock, including a pause for a missing source."""
    candidates = [r for r in records if r.signature and inputs.rows.get(r.signature, {}).get("fix")]
    if not candidates:
        return {}
    trial = decision_store.generation(conn).live == "legacy"
    scopes = Counter(r.signature for r in candidates)
    loss = any(r.decision.reason == "loss" and r.decision.status == "active" for r in records)
    results = {}
    for item in candidates:
        row = inputs.rows[item.signature]
        facts = row["fix"]
        deployed = _deployment(facts, now)
        if not deployed or item.kind not in ("defect", "setup", "outage", "scheduled", "latency"):
            continue
        if item.issue != (row.get("issue") or {}).get("ref") or not _linked(
            conn, item, row.get("task_id", ""), trial=trial and scopes[item.signature] == 1
        ):
            continue
        deployment, at = deployed
        previous = _checkpoint(conn, item.key, deployment)
        through = previous.through if previous else at
        signal = inputs.signals.get(item.key)
        # Only a plain service/signature log has no registered repeat. An operation,
        # job or direct test cannot become a log-only fix when its answer disappears.
        log_only = item.kind == "defect" and item.key == f"{item.source}:{item.signature}"
        registered = not log_only or bool(
            signal and (signal.evidence.checked_at or any(f.operation for f in signal.evidence.failures))
        )
        fix = previous.fix if previous else Fix(item.key, deployment, at, item.kind, registered)
        evidence = Evidence(now, now, now)
        if fix.kind == item.kind and not _changed(conn, facts["sha"], at, now):
            if item.kind == "latency":
                route = item.key.removeprefix("GET ")
                if inputs.route_signatures.get(route) == item.signature and route in inputs.routes:
                    evidence = _route(fix, *inputs.routes[route], replay_history=through == at)
            elif signal and (signal.source, signal.signature, signal.evidence.kind) == (
                item.source,
                item.signature,
                item.kind,
            ):
                evidence = _signal(conn, fix, signal.evidence, now)
        if through < now - store.WEEK or not _covered(inputs, item, now) or (registered and not fix.registered):
            # Once deploy records age out we cannot reconstruct a missing version chain.
            evidence = replace(evidence, valid_until=now)
        if evidence.valid_until > now and (dropped := inputs.signals.get(f"loss:{item.source}")):
            # The loss report dates the irrecoverable gap. A later passing probe lifts
            # the veto but does not restore tests or quiet time from before the loss.
            evidence = replace(
                evidence, lost_through=dropped.evidence.since, loss=evidence.loss or dropped.evidence.loss
            )
        evidence = replace(evidence, loss=loss or evidence.loss, blocked=bool(item.blocked) or evidence.blocked)
        results[item.key] = verification_clock.record(conn, decisions.GENERATION, fix, evidence, now)
    return results


def gate(
    conn: psycopg.Connection, problem: dict[str, Any], now: datetime
) -> Literal["legacy", "wait", "verify", "regress"]:
    """Read the evidence for verifying._one's raw row. Tracker permissions and holds still apply."""
    generation = decision_store.generation(conn, lock=True)
    if generation.live == "legacy":
        return "legacy"
    if generation.live != decisions.GENERATION or not generation.completed_at or not generation.delivery_ok:
        return "wait"
    try:
        row = store._row(conn, problem["signature"])
    except store.NotFound:
        return "wait"
    if any(row.get(k) != problem.get(k) for k in ("state", "issue_ref", "fix_task_id", "fix_sha", "deployed_at")):
        return "wait"
    deployed = _deployment(store._fix(row) or {}, now)
    if not deployed or row.get("issue_missing_at") or _changed(conn, row["fix_sha"], deployed[1], now):
        return "wait"
    link = conn.execute(
        "SELECT scoped_key FROM planner.health_repair_issue WHERE ref = %s AND generation = %s",
        (row["issue_ref"], decisions.GENERATION),
    ).fetchone()
    found = decision_store.locked(conn, [link[0]]) if link else []
    if not found:
        return "wait"
    item = found[0]
    if (
        item.signature != row["signature"]
        or item.issue != row["issue_ref"]
        or item.dismissed
        or item.blocked
        or not generation.completed_at == item.evaluated_at <= now < item.valid_until
        or now >= generation.completed_at + decisions.STALL
        or item.decision.status == "unknown"
        or not _linked(conn, item, row["fix_task_id"], trial=False)
    ):
        return "wait"
    clock = _checkpoint(conn, item.key, deployed[0])
    if not clock or clock.fix.kind != item.kind or clock.reason in ("coverage", "loss", "blocked", "provisional"):
        return "wait"
    if clock.verified and row["state"] == rules.FIX_MERGED and item.decision.status != "active":
        return "verify"
    verdict = store.checked(row) or {}
    checked = reading.at({"time_utc": verdict.get("at")})
    if (
        clock.regression
        and clock.decision
        and clock.decision.reason != "repeat"
        and item.decision.status == "active"
        and item.decision.reason != "repeat"
        and verdict.get("verdict") == rules.BUG
        and model_permission.matches(authorization.Permit(item.signature, "assess", item), verdict)
        and checked
        and clock.regressed_at
        and max(item.opened_at, clock.regressed_at, clock.reset_at) <= checked <= now
    ):
        return "regress"
    return "wait"
