"""The current System Health decisions, their replay inputs and the changes awaiting delivery."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import class_row
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from meta_harness.health import policy, rules
from meta_harness.health.decisions import GENERATION, STALL, Record

_RECORD = TypeAdapter(Record)
_SIGNAL = TypeAdapter(policy.SignalEvidence)
ROLLBACK = timedelta(days=7)


@dataclass(frozen=True)
class Generation:
    live: str
    completed_at: datetime | None
    reader_at: datetime | None
    delivery_ok: bool
    complete_since: datetime | None
    run_id: UUID | None = None
    switched_at: datetime | None = None

    def can_roll_back(self, now: datetime) -> bool:
        """Keep the old rules available for seven days after the switch."""
        at = self.switched_at
        return self.live == GENERATION and at is not None and at <= now < at + ROLLBACK

    @property
    def rolled_back(self) -> bool:
        """Only a reviewed rollback keeps safety decisions live under the old rules."""
        return self.live == "legacy" and self.run_id is not None


def generation(conn: psycopg.Connection, *, lock: bool = False) -> Generation:
    """Hold the generation across the pass, or across a command that depends on it."""
    with conn.cursor(row_factory=class_row(Generation)) as cur:
        row = cur.execute(
            "SELECT live, completed_at, reader_at, delivery_ok, complete_since, run_id, switched_at "
            "FROM planner.health_generation "
            "WHERE singleton" + (" FOR UPDATE" if lock else "")
        ).fetchone()
        assert row is not None
        return row


def snapshot(conn: psycopg.Connection, source: str, at: datetime, facts: list[dict[str, Any]] | None) -> None:
    """Only a successful complete read can replace an owner's facts. Ignore older reads finishing late."""
    if facts is None:
        conn.execute(
            "UPDATE planner.health_owner_snapshot SET failed_at = %s WHERE source = %s "
            "AND checked_at <= %s AND (failed_at IS NULL OR failed_at < %s)",
            (at, source, at, at),
        )
        return
    conn.execute(
        "INSERT INTO planner.health_owner_snapshot AS s (source, checked_at, facts) VALUES (%s, %s, %s) "
        "ON CONFLICT (source) DO UPDATE SET checked_at = EXCLUDED.checked_at, facts = EXCLUDED.facts, "
        "failed_at = NULL WHERE EXCLUDED.checked_at > GREATEST(s.checked_at, s.failed_at)",
        (source, at, Jsonb(facts)),
    )


def owner(conn: psycopg.Connection, source: str, now: datetime) -> tuple[datetime | None, list[dict[str, Any]]]:
    """Keep last known blocks through an outage, but never report a stale read as a current confirmation."""
    row = conn.execute(
        "SELECT checked_at, facts, failed_at FROM planner.health_owner_snapshot WHERE source = %s", (source,)
    ).fetchone()
    if row is None:
        return None, []
    at, facts, failed = row
    return (at if not failed and now - STALL < at <= now else None), facts


def load(conn: psycopg.Connection) -> dict[str, Record]:
    """Load one generation for evaluation. Readers still need to check the validity deadlines."""
    rows = conn.execute("SELECT record FROM planner.health_decision WHERE generation = %s", (GENERATION,))
    records = (_RECORD.validate_python(data) for (data,) in rows)
    return {item.key: item for item in records}


def defects(conn: psycopg.Connection) -> list[tuple[Record, policy.SignalEvidence]]:
    """Use the inputs from the same evaluation as each saved defect, not a later live sample."""
    rows = conn.execute(
        "SELECT record, inputs->'facts' FROM planner.health_decision "
        "WHERE generation=%s AND record->>'kind'=%s AND jsonb_typeof(inputs->'facts')='object' "
        "ORDER BY evaluated_at DESC, scoped_key",
        (GENERATION, rules.DEFECT),
    )
    return [(_RECORD.validate_python(record), _SIGNAL.validate_python(facts)) for record, facts in rows]


def locked(conn: psycopg.Connection, keys: list[str]) -> list[Record]:
    rows = conn.execute(
        "SELECT record FROM planner.health_decision WHERE generation = %s AND scoped_key = ANY(%s) "
        "ORDER BY scoped_key FOR UPDATE",
        (GENERATION, keys),
    )
    return [_RECORD.validate_python(data) for (data,) in rows]


def covers_signatures(conn: psycopg.Connection, signatures: list[str], keys: list[str]) -> bool:
    """The generation lock must cover every scope a signature-wide write would change."""
    return not conn.execute(
        "SELECT 1 FROM planner.health_decision WHERE generation = %s AND record->>'signature' = ANY(%s) "
        "AND NOT (scoped_key = ANY(%s)) LIMIT 1",
        (GENERATION, signatures, keys),
    ).fetchone()


def invalidate(conn: psycopg.Connection, keys: list[str], at: datetime) -> None:
    """A choice can change every member's permission. Do not accept the same selection twice."""
    for old in locked(conn, keys):
        changed = replace(old, valid_until=at, revision=old.revision + 1)
        conn.execute(
            "UPDATE planner.health_decision SET valid_until = %s, revision = %s, record = %s "
            "WHERE generation = %s AND scoped_key = %s",
            (at, changed.revision, Jsonb(_RECORD.dump_python(changed, mode="json")), GENERATION, old.key),
        )


def save(
    conn: psycopg.Connection,
    record: Record,
    inputs: dict[str, Any],
    prior: Record | None,
    *,
    live: bool,
    safety_only: bool = False,
) -> None:
    """Save the new evidence position and queue a change atomically. Only live changes may leave the database."""
    decision = record.decision
    expired = decision.end if decision.status == "expired" else None
    conn.execute(
        "INSERT INTO planner.health_decision (generation, scoped_key, episode, revision, evaluated_at, valid_until, "
        "expired_at, record, inputs) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (generation, scoped_key) DO UPDATE SET episode = EXCLUDED.episode, "
        "revision = EXCLUDED.revision, evaluated_at = EXCLUDED.evaluated_at, valid_until = EXCLUDED.valid_until, "
        "expired_at = EXCLUDED.expired_at, record = EXCLUDED.record, inputs = EXCLUDED.inputs",
        (
            GENERATION,
            record.key,
            record.episode,
            record.revision,
            record.evaluated_at,
            record.valid_until,
            expired,
            Jsonb(_RECORD.dump_python(record, mode="json")),
            Jsonb(inputs),
        ),
    )
    if prior and record.revision == prior.revision:
        return
    from meta_harness.health import delivery

    # A release invalidates the safety card too, even when a routine symptom remains.
    pending = live or (safety_only and (delivery.safety(record) or delivery.safety(prior)))
    conn.execute(
        "INSERT INTO planner.health_transition (generation, scoped_key, episode, revision, occurred_at, kind, "
        "source, version, status, priority, reason, action, owner, prior_ask, pending) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (
            GENERATION,
            record.key,
            record.episode,
            record.revision,
            record.evaluated_at,
            record.kind,
            record.source,
            decision.version,
            decision.status,
            decision.priority,
            decision.reason,
            record.step.action,
            record.step.owner,
            record.prior_ask,
            pending,
        ),
    )
    if not pending:
        return

    for episode, action, peak in delivery.alerts(record):
        if not live and action != "safety":
            continue
        conn.execute(
            "INSERT INTO planner.health_notice (generation, scoped_key, episode, action, peak, occurred_at) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (GENERATION, record.key, episode, action, peak, record.evaluated_at),
        )


def finish(
    conn: psycopg.Connection, now: datetime, reader_at: datetime | None, delivery_ok: bool, complete: bool
) -> None:
    """Record the latest pass and whether the Health brief has complete evidence."""
    conn.execute(
        "UPDATE planner.health_generation SET completed_at = %s, reader_at = %s, delivery_ok = %s, "
        "complete_since = CASE WHEN NOT %s THEN NULL WHEN completed_at > %s THEN COALESCE(complete_since, %s) "
        "ELSE %s END WHERE singleton",
        (now, reader_at, delivery_ok, complete, now - STALL, now, now),
    )
    keep = now - timedelta(days=30)
    conn.execute("DELETE FROM planner.health_switch WHERE COALESCE(applied_at, approved_at) < %s", (keep,))
    conn.execute(
        "DELETE FROM planner.health_notice n WHERE occurred_at < %s AND NOT EXISTS ("
        "SELECT 1 FROM planner.health_decision d WHERE d.generation = n.generation "
        "AND (d.episode = n.episode OR d.record->>'permission_episode' = n.episode::text) AND d.expired_at IS NULL)",
        (keep,),
    )
    conn.execute("DELETE FROM planner.health_transition WHERE NOT pending AND occurred_at < %s", (keep,))
    conn.execute(
        "DELETE FROM planner.health_decision WHERE expired_at < %s AND record->>'issue' IS NULL "
        "AND record->>'dismissed' = 'false' AND NOT EXISTS (SELECT 1 FROM planner.health_transition t "
        "WHERE t.generation = health_decision.generation AND t.scoped_key = health_decision.scoped_key)",
        (keep,),
    )
