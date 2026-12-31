"""The planner's record of which repair may start, and which starts Temporal may have accepted.

The generation lock orders a claim and its consumption with expiry. Neither transaction waits for
Temporal. A consumed claim belongs to one attempt even if its episode ends before the reply arrives.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, errors
from meta_harness.health import authorization, decision_store, goals, selection, settings
from meta_harness.health.decisions import GENERATION, Record
from meta_harness.planner import goal_types, store
from meta_harness.tasks import store as tasks

Operation = Literal["check", "claim", "consume", "retry", "running", "direct"]
OVERDUE = timedelta(minutes=3)
MISSING = "System health has not linked this task to a repair. Check its issues."
CHANGED = "The repair changed. Check System health before starting it again."
EXPIRED = "The problem expired before the repair started."
PENDING = "Muxxy is checking whether Temporal started this repair."
DUPLICATE = "Temporal already started this repair attempt."


def live(conn: psycopg.Connection | None = None) -> bool:
    """Keep the legacy services independent of the new planner routes throughout comparison."""
    if conn is not None:
        return decision_store.generation(conn).live != "legacy"
    with db.session(autocommit=True) as session:
        return decision_store.generation(session).live != "legacy"


def attach_issue(conn: psycopg.Connection, record: Record, ref: str) -> None:
    """Keep a verified filing result even if it arrived after expiry. Never reassign an old part."""
    if decision_store.generation(conn, lock=True).live != GENERATION:
        return
    identity = (GENERATION, record.key, record.episode, record.revision, record.decision.version)
    conn.execute(
        "INSERT INTO planner.health_repair_issue (ref, generation, scoped_key, episode, revision, policy_version) "
        "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
        (ref, *identity),
    )
    saved = conn.execute(
        "SELECT generation, scoped_key, episode, revision, policy_version FROM planner.health_repair_issue "
        "WHERE ref = %s",
        (ref,),
    ).fetchone()
    if saved != identity:
        raise errors.NotNow(CHANGED)


def attach_task(conn: psycopg.Connection, task_id: str, refs: Sequence[str]) -> None:
    """Bind a task to all its verified parts at once. Redelivery may not change that set."""
    if decision_store.generation(conn, lock=True).live != GENERATION:
        return
    parts = sorted(set(refs))
    if not parts or conn.execute(
        "SELECT ref FROM planner.health_repair_issue WHERE generation = %s AND ref = ANY(%s)",
        (GENERATION, parts),
    ).rowcount != len(parts):
        raise errors.NotNow(MISSING)
    conn.execute(
        "INSERT INTO planner.health_repair_task (task_id, refs) VALUES (%s,%s) ON CONFLICT DO NOTHING",
        (task_id, parts),
    )
    if _refs(conn, task_id) != parts:
        raise errors.NotNow(CHANGED)


def _refs(conn: psycopg.Connection, task_id: str) -> list[str]:
    row = conn.execute("SELECT refs FROM planner.health_repair_task WHERE task_id = %s", (task_id,)).fetchone()
    return row[0] if row else []


def _current(
    conn: psycopg.Connection, refs: list[str], generation: decision_store.Generation, now: datetime | None
) -> tuple[str, list[Record]]:
    """A filed issue changes the next step to follow. It cannot revive an old episode or replace a missing one."""
    parts = conn.execute(
        "SELECT scoped_key, episode, revision, policy_version FROM planner.health_repair_issue "
        "WHERE generation = %s AND ref = ANY(%s)",
        (generation.live, refs),
    ).fetchall()
    if len(parts) != len(refs):
        return MISSING, []
    records = decision_store.locked(conn, sorted({part[0] for part in parts}))
    at = now or datetime.now(UTC)
    current = {item.key: item.current(at, generation.completed_at) for item in records}
    for key, episode, revision, version in parts:
        item = current.get(key)
        if not item:
            return MISSING, []
        if item.episode != episode or item.decision.status == "expired":
            return EXPIRED, []
        if (
            item.decision.status != "active"
            or item.dismissed
            or item.decision.version != version
            or item.decision.priority not in ("high", "critical")
            or item.decision.reason == "repeat"
            or item.revision < revision
            or not (item.step.action == "follow" or item.revision == revision and item.step.action in ("file", "send"))
        ):
            return CHANGED, []
    return "", records


def permitted(conn: psycopg.Connection, ref: str, *, now: datetime | None = None) -> bool:
    """Check a self-healing intake before doing work. A label by itself grants nothing."""
    generation = decision_store.generation(conn, lock=True)
    return generation.live == "legacy" or (
        generation.live == GENERATION and not _current(conn, [ref], generation, now)[0]
    )


def repair_goal(goal: dict[str, Any]) -> bool:
    """Recognize both the watch and older goals created for a single health problem."""
    return goal_types.is_self_healing(goal) or goals.signature_of(goal) is not None


def guard_task(refs: Sequence[str], task_id: str | None = None) -> None:
    """Check every issue before creation. Keep the task link even if expiry raced the reply."""
    with db.session() as conn, conn.transaction():
        generation = decision_store.generation(conn, lock=True)
        if generation.live == "legacy":
            return
        if generation.live != GENERATION or not refs:
            raise errors.NotNow(MISSING)
        if task_id is not None:
            attach_task(conn, task_id, refs)
        reason, _ = _current(conn, sorted(set(refs)), generation, None)
    if reason:
        raise errors.NotNow(reason)


def _repair(conn: psycopg.Connection, task: dict) -> bool:
    """Recognize missing links without treating an ordinary task as a health repair."""
    if conn.execute(
        "SELECT 1 FROM planner.health_repair_issue WHERE ref = %s "
        "UNION ALL SELECT 1 FROM planner.health_problem WHERE issue_ref = %s OR fix_task_id = %s LIMIT 1",
        (task["external_ref"], task["external_ref"], task["id"]),
    ).fetchone():
        return True
    if task.get("parent_task_id") and _refs(conn, task["parent_task_id"]):
        return True
    if not task.get("goal_id"):
        return False
    return repair_goal(store.get(conn, task["goal_id"]))


def check(
    conn: psycopg.Connection,
    task_id: str,
    attempt: int,
    revision: int,
    operation: Operation,
    claim: UUID | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Authorize this exact task version. Only consume may grant a caller permission to contact Temporal."""
    generation = decision_store.generation(conn, lock=True)
    if generation.live != GENERATION:
        if generation.live == "legacy" and operation != "consume":
            return {"state": "ordinary"}
        return {"state": "held", "reason": CHANGED}
    tasks.hold(conn, task_id)
    task = tasks.get(conn, task_id)
    refs = _refs(conn, task_id)
    if not refs and not _repair(conn, task):
        return {"state": "ordinary"}
    if not refs:
        return {"state": "held", "reason": MISSING}
    if (attempt, revision) != (task["retries"], task["status_revision"]):
        return {"state": "held", "reason": CHANGED}
    with conn.cursor(row_factory=dict_row) as cur:
        start = cur.execute(
            "SELECT * FROM planner.health_start WHERE task_id = %s AND state <> 'absent' "
            "ORDER BY attempt DESC LIMIT 1 FOR UPDATE",
            (task_id,),
        ).fetchone()
    same = start and start["attempt"] == attempt
    if operation == "running":
        # An accepted workflow can reach the worker before the scheduler gets its reply.
        if start and same and start["state"] in ("sending", "accepted"):
            return {"state": "allowed"}
        return {"state": "held", "reason": CHANGED}
    if operation == "consume":
        if (
            not start
            or not same
            or start["claim"] != claim
            or start["state"] != "intent"
            or start["task_revision"] != revision
        ):
            return {"state": "held", "reason": CHANGED}
    elif start and start["state"] != "accepted":
        return {"state": "held", "reason": PENDING}
    elif same and operation != "retry":
        return {"state": "held", "reason": DUPLICATE}
    if (
        operation == "direct"
        or operation in ("claim", "consume")
        and (task["status"] != "queued" or task["cancel_requested"])
    ):
        return {"state": "held", "reason": CHANGED}
    reason, records = _current(conn, refs, generation, now)
    if reason:
        return {"state": "expired" if reason == EXPIRED else "held", "reason": reason}
    try:
        config = settings.current()
        for item in records:
            authorization.Permit(item.signature, "retry", item, config).require(conn)
    except (authorization.Stale, errors.NotThere):
        return {"state": "held", "reason": CHANGED}
    if (
        operation == "retry"
        and task["status"] == "failed"
        and not any(
            item.decision.last_failure
            and item.decision.last_failure > datetime.fromisoformat(task["status_changed_at"])
            for item in records
        )
    ):
        return {"state": "held", "reason": "System health needs new evidence before retrying this failed repair."}
    selected = [selection.member(item).model_dump(mode="json") for item in records]
    if operation == "claim":
        token = uuid4()
        conn.execute(
            "INSERT INTO planner.health_start (claim, task_id, attempt, task_revision, workflow_id, decisions, state) "
            "VALUES (%s,%s,%s,%s,%s,%s,'intent')",
            (token, task_id, attempt, revision, task_id, Jsonb(selected)),
        )
        return {"state": "intent", "claim": str(token), "workflow_id": task_id}
    if operation == "consume":
        if not start or start["decisions"] != selected:
            return {"state": "held", "reason": CHANGED}
        conn.execute(
            "UPDATE planner.health_start SET state = 'sending', sent_at = clock_timestamp() WHERE claim = %s", (claim,)
        )
        return {"state": "sending", "workflow_id": start["workflow_id"]}
    return {"state": "allowed"}


def pending(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Return unresolved claims even when a task changed status or the episode ended."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT task_id, attempt, workflow_id, claim, state, claimed_at <= clock_timestamp() - %s AS overdue "
            "FROM planner.health_start WHERE state IN ('intent', 'sending') ORDER BY claimed_at",
            (OVERDUE,),
        ).fetchall()


def settle(conn: psycopg.Connection, claim: UUID, accepted: bool) -> None:
    """Record a confirmed outcome. A late or repeated answer cannot change another claim's state."""
    outcome = "accepted" if accepted else "absent"
    row = conn.execute("SELECT state FROM planner.health_start WHERE claim = %s FOR UPDATE", (claim,)).fetchone()
    allowed = ("sending", "accepted") if accepted else ("intent", "sending", "absent")
    if not row or row[0] not in allowed:
        raise errors.NotNow(CHANGED)
    if row[0] != outcome:
        conn.execute(
            "UPDATE planner.health_start SET state = %s, settled_at = clock_timestamp() WHERE claim = %s",
            (outcome, claim),
        )
