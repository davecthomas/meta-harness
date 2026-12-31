"""Which comparison periods can support a change to the live System Health rules."""

from datetime import datetime, timedelta
from hashlib import sha256

import psycopg
from pydantic_core import to_json

from meta_harness.health import decision_store, policy, rules
from meta_harness.health.decisions import GENERATION, STALL

TRIAL = timedelta(weeks=4)
ROLLBACK = timedelta(days=7)


def fallback(generation: decision_store.Generation, now: datetime) -> bool:
    """Keep the old freshness answers current only while a rollback can use them."""
    switched = generation.switched_at
    return generation.live == GENERATION and switched is not None and switched <= now < switched + ROLLBACK


def version(lines: rules.Lines, mode: str) -> str:
    """A different filing rule or priority threshold changes the answer even at the same code version."""
    return sha256(to_json((GENERATION, policy.SignalPolicy(lines), policy.LatencyPolicy(), mode))).hexdigest()


def _covered(conn: psycopg.Connection, since: datetime, end: datetime) -> bool:
    """Check the saved intervals independently of the pass clock. An empty task snapshot can be valid."""
    spans = conn.execute(
        "SELECT started_at, sampled_at, complete, facts FROM planner.health_comparison "
        "WHERE generation=%s AND started_at >= (SELECT max(started_at) FROM planner.health_comparison "
        "WHERE generation=%s AND started_at <= %s) ORDER BY started_at",
        (GENERATION, GENERATION, since),
    )
    through = None
    for start, sampled, complete, facts in spans:
        if not complete or sampled < start or sampled > end:
            return False
        if through is None:
            if start > since:
                return False
        elif start <= through or start - through >= STALL:
            return False
        if not isinstance(facts.get("current"), list) or not isinstance(facts.get("proposed"), list):
            return False
        blocks = facts.get("blocks")
        if not isinstance(blocks, dict) or any(block.get("detected") is not True for block in blocks.values()):
            return False
        through = sampled
    return through == end


def refusal(conn: psycopg.Connection, generation: decision_store.Generation, expected: str, now: datetime) -> str:
    """Check the comparison again under the switch lock. Approval cannot override a missed blocker."""
    end = generation.completed_at
    if not end or not now - STALL < end <= now or not generation.delivery_ok:
        return "Wait for System health to finish a check and confirm that events are arriving."
    if generation.live == GENERATION:
        if not fallback(generation, now):
            return "You can switch back only during the first seven days."
        return ""
    since = end - TRIAL
    if (
        generation.live != "legacy"
        or generation.trial_policy != expected
        or not generation.complete_since
        or generation.complete_since > since
    ):
        return "System health needs four complete weeks of comparisons under the current rules."
    if not _covered(conn, since, end):
        return "The comparison has a gap or missed a blocked task. Check the trial report."
    from meta_harness.health import ask_audit

    if not ask_audit.complete(conn, since, end):
        return "The trial report lacks evidence for one or more requests in Needs you."
    return ""
