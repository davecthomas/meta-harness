"""Replay the local Health evidence and activate only the dispositions a sysadmin reviewed."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from pydantic_core import to_json

from meta_harness import errors
from meta_harness.events import following
from meta_harness.health import (
    cutoffs,
    decision_store,
    evidence,
    filing,
    notice_inventory,
    policy,
    preview,
    problem_inventory,
    repair_inventory,
    service,
    settings,
    store,
)
from meta_harness.health.decisions import GENERATION, Record


@dataclass(frozen=True)
class Candidate:
    plan: preview.Preview
    inputs: service.Inputs
    previous: dict[str, Record]
    records: dict[str, Record]


def _candidate(
    conn: psycopg.Connection, generation: decision_store.Generation, config: settings.Settings, now: datetime
) -> Candidate:
    """Rebuild all three inventories in one snapshot. The first Inbox page is never the cutoff."""
    mode = filing.mode(config)
    visible = store.listed(conn, now)
    rows = store.candidates(conn, now)
    previous = decision_store.load(conn)
    inputs = evidence.gather(conn, now, previous, rows)
    evaluated = service.evaluate(inputs, previous, config.lines, mode, now)
    records = {r.key: r for r in evaluated}
    rollback = generation.live == GENERATION
    end = generation.completed_at
    refusal = ""
    if rollback and not generation.can_roll_back(now):
        refusal = "You can switch back only during the first seven days."
    elif not end or end > now or not following.hears():
        refusal = "Wait for System health to finish a check and confirm that events are arriving."
    elif generation.live not in ("legacy", GENERATION) or not service.covered(inputs, evaluated):
        refusal = "Some reports are missing or out of date. Check System health before switching."
    sources = {
        "problems": list(problem_inventory.inventory(conn, records, rows, visible, mode, now=now, rollback=rollback)),
        "repairs": list(repair_inventory.inventory(conn, records, now)),
        "notices": list(notice_inventory.inventory(conn, records, now)),
    }
    clocks, gap = cutoffs.check(conn, inputs, now)
    # A change of tracker or assignee invalidates approval even when the filing mode stays the same.
    reviewed_policy = sha256(
        to_json((GENERATION, policy.SignalPolicy(config.lines), policy.LatencyPolicy(), mode, config))
    ).hexdigest()
    plan = preview.Preview(generation.run_id, rollback, reviewed_policy, clocks, sources, refusal or gap)
    return Candidate(plan, inputs, previous, records)


def inspect(conn: psycopg.Connection, *, now: datetime | None = None) -> preview.Preview:
    """A preview cannot grant work or consume an Inbox receipt."""
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        config = settings.snapshot(conn, lock=False)
        return _candidate(conn, decision_store.generation(conn), config, now or datetime.now(UTC)).plan


def resolve(conn: psycopg.Connection, digest: str, identity: str, key: str | None, actor: str) -> None:
    """Use the server's repair evidence. The choice grants nothing until a new preview passes review."""
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        generation = decision_store.generation(conn, lock=True)
        now = datetime.now(UTC)
        candidate = _candidate(conn, generation, settings.snapshot(conn, lock=False), now)
        if candidate.plan.digest() != digest or (key is not None and key not in candidate.records):
            raise errors.NotNow(preview.CHANGED)
        for row in candidate.plan.sources["repairs"]:
            if row["id"] == identity:
                repair_inventory.resolve(conn, row, key, actor, now)
                return
        raise errors.NotNow(preview.CHANGED)


def apply(conn: psycopg.Connection, run_id: UUID, actor: str, *, now: datetime | None = None) -> None:
    """The new authority, historical receipts and repair links become visible in the same commit."""
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        conn.execute("SET LOCAL lock_timeout = '3s'")
        generation = decision_store.generation(conn, lock=True)
        config = settings.snapshot(conn, lock=True)
        at = now or datetime.now(UTC)
        candidate = _candidate(conn, generation, config, at)
        plan = candidate.plan
        preview.approved(conn, run_id, actor, plan)
        # The filing receipt needs the reviewed link even when the old signature is ambiguous.
        repair_inventory.apply(conn, run_id, plan.sources["repairs"], candidate.records, at, rollback=plan.rollback)
        notice_inventory.apply(conn, run_id, plan.sources["notices"], candidate.records, at, rollback=plan.rollback)
        mode = filing.mode(config)
        for key, item in candidate.records.items():
            # Retain episode identity for receipts. Invalidate even an unchanged selection across switches.
            decision_store.save(
                conn,
                replace(item, revision=item.revision + 1),
                service.replay_inputs(item, candidate.inputs, config.lines, mode),
                candidate.previous.get(key),
                live=False,
            )
        conn.execute(
            "UPDATE planner.health_generation SET live=%s,run_id=%s,switched_at=%s,completed_at=%s,"
            "reader_at=%s,delivery_ok=true,complete_since=NULL WHERE singleton",
            ("legacy" if plan.rollback else GENERATION, run_id, at, at, candidate.inputs.reader_at),
        )
        applied = conn.execute(
            "UPDATE planner.health_switch SET applied_at=%s,applied_cutoffs=%s WHERE id=%s AND applied_at IS NULL",
            (at, Jsonb(plan.cutoffs), run_id),
        )
        if not applied.rowcount:
            raise errors.NotNow(preview.CHANGED)
