"""A replay can explain a problem. Only a later failure can start automatic work."""

from datetime import datetime

import psycopg

from meta_harness.health import decision_store, decisions, deploys, policy, rules, store


def unguarded(generation: decision_store.Generation) -> bool:
    """Only the original comparison period predates switch checks. Rollback does not restore it."""
    return generation.live == "legacy" and generation.switched_at is None and generation.run_id is None


def _after(answer: policy.Decision, cutoff: datetime) -> bool:
    at = answer.sample.last_slow if answer.sample else answer.last_failure
    return at is not None and cutoff < at <= answer.end


def fresh(record: decisions.Record, generation: decision_store.Generation) -> bool:
    """Use occurrence time, never receipt, evaluation or revision time. Provisional traffic cannot suffice."""
    cutoff = generation.switched_at
    if cutoff is None:
        return generation.run_id is None
    if not _after(record.decision, cutoff):
        return False
    if record.settled is not None:
        return _after(record.settled, cutoff)
    return record.kind != "latency"


def legacy(conn: psycopg.Connection, signature: str, generation: decision_store.Generation) -> bool:
    """Use the live legacy evaluator's sightings, not the parallel decision or the latest log timestamp."""
    if unguarded(generation):
        return True
    cutoff = generation.switched_at
    return bool(cutoff and store.seen_after(conn, signature, cutoff))


def legacy_repair(
    conn: psycopg.Connection, record: decisions.Record, generation: decision_store.Generation, *, manual: bool = False
) -> bool:
    """Use a backfilled link only for identity. A rollback must honor the live issue's holds."""
    if record.ambiguous or not record.issue or not (manual or legacy(conn, record.signature, generation)):
        return False
    try:
        row = store._row(conn, record.signature)
    except store.NotFound:
        return False
    verdict = store.checked(row)
    if not verdict or verdict["verdict"] != rules.BUG:
        return False
    # A legacy verdict has no episode. A scoped verdict must belong to this exact repair.
    if verdict.get("generation", decisions.GENERATION) != decisions.GENERATION:
        return False
    if verdict.keys() & {"generation", "key", "episode"} and not decisions.matches(verdict, record.key, record.episode):
        return False
    return (
        row["issue_ref"] == record.issue
        and not row["issue_missing_at"]
        and not row["issue_closed_at"]
        and row["state"] in (rules.FILED, rules.FIXING)
        and row["priority"] == rules.HIGH
        and store.applying(row)
        and store.labeled(row)
    )


def eligible(conn: psycopg.Connection, generation: decision_store.Generation) -> set[str] | None:
    """Filter a whole legacy queue before applying its limit. None means the trial has never switched."""
    if unguarded(generation):
        return None
    cutoff = generation.switched_at
    if not cutoff:
        return set()
    windows = deploys.windows(conn, cutoff)
    return {
        signature
        for signature, sightings in store._sightings(conn, cutoff).items()
        if any(s.at > cutoff and not deploys.inside(s, windows) for s in sightings)
    }
