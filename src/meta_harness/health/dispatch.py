"""The planner's record of which repair may start, and which starts Temporal may have accepted.

The generation lock orders a claim and its consumption with expiry. Neither transaction waits for
Temporal. A consumed claim belongs to one attempt even if its episode ends before the reply arrives.
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, errors, shown
from meta_harness.health import authorization, decision_store, goals, replay_guard, selection, settings
from meta_harness.health import store as health_store
from meta_harness.health.decisions import GENERATION, Record
from meta_harness.planner import goal_types, store
from meta_harness.tasks import repair_history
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
        return not replay_guard.unguarded(decision_store.generation(conn))
    with db.session(autocommit=True) as session:
        return live(session)


def legacy_start(task_id: str) -> Literal["check", "sending", "running"]:
    """Record a queued start or recognize a workflow the scheduler already started."""
    with db.session() as conn, conn.transaction():
        if not replay_guard.unguarded(decision_store.generation(conn, lock=True)):
            return "check"
        if repair_history.sending(conn, task_id):
            return "sending"
        if tasks.hold(conn, task_id)["status"] in shown.LIVE:
            return "running"
        raise errors.NotNow(CHANGED)


def attach_issue(conn: psycopg.Connection, record: Record, ref: str) -> None:
    """Keep a verified filing result even if it arrived after expiry. Never reassign an old part."""
    if replay_guard.unguarded(decision_store.generation(conn, lock=True)):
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
    if replay_guard.unguarded(decision_store.generation(conn, lock=True)):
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
    conn: psycopg.Connection,
    refs: list[str],
    generation: decision_store.Generation,
    now: datetime | None,
    *,
    sent: dict | None = None,
) -> tuple[str, list[Record]]:
    """A filed issue changes the next step to follow. It cannot revive an old episode or replace a missing one."""
    parts = conn.execute(
        "SELECT scoped_key, episode, revision, policy_version FROM planner.health_repair_issue "
        "WHERE generation = %s AND ref = ANY(%s)",
        (GENERATION, refs),
    ).fetchall()
    if len(parts) != len(refs):
        return MISSING, []
    records = decision_store.locked(conn, sorted({part[0] for part in parts}))
    at = now or datetime.now(UTC)
    current = {item.key: item.current(at, generation.completed_at) for item in records}
    if any(key not in current for key, *_ in parts):
        return MISSING, []
    # Retiring a queued attempt starts no work. Check every part before a replay hold can mask expiry.
    if generation.live == GENERATION and any(
        current[key].episode != episode or current[key].decision.status == "expired" for key, episode, *_ in parts
    ):
        return EXPIRED, []
    for key, episode, revision, version in parts:
        item = current[key]
        if sent and (
            sent["key"] != key
            or sent["episode"] != str(episode)
            or sent["issue"] != item.issue
            or not (
                item.revision == sent["revision"]
                or item.revision == sent["revision"] + 1
                and item.step.action == "follow"
            )
        ):
            return CHANGED, []
        if generation.live == "legacy":
            # Keep the split's original identity, but only legacy sightings and holds count on rollback.
            if item.episode != episode or not replay_guard.legacy_repair(conn, item, generation, manual=bool(sent)):
                return CHANGED, []
            continue
        if not sent and not replay_guard.fresh(item, generation):
            return CHANGED, []
        if (
            item.decision.status != "active"
            or item.dismissed
            or item.decision.version != version
            or item.decision.priority not in ("high", "critical")
            or item.decision.reason == "repeat"
            or item.revision < revision
            or not (
                item.step.action == "follow"
                or item.revision == revision
                and item.step.action in ("file", "send")
                or sent
                and item.step.action == "send"
            )
        ):
            return CHANGED, []
    return "", records


def permitted(conn: psycopg.Connection, ref: str, *, now: datetime | None = None) -> bool:
    """Check a self-healing intake before doing work. A label by itself grants nothing."""
    from meta_harness.health import repair_inventory

    generation = decision_store.generation(conn, lock=True)
    if replay_guard.unguarded(generation) or repair_inventory.unrelated(conn, ref=ref):
        return True
    return generation.live in ("legacy", GENERATION) and not _current(conn, [ref], generation, now)[0]


def repair_goal(goal: dict[str, Any]) -> bool:
    """Recognize both the watch and older goals created for a single health problem."""
    return goal_types.is_self_healing(goal) or goals.signature_of(goal) is not None


def guard_task(refs: Sequence[str], task_id: str | None = None) -> None:
    """Check every issue before creation. Keep the task link even if expiry raced the reply."""
    from meta_harness.health import repair_inventory

    with db.session() as conn, conn.transaction():
        generation = decision_store.generation(conn, lock=True)
        if replay_guard.unguarded(generation):
            return
        if generation.live not in ("legacy", GENERATION) or not refs:
            raise errors.NotNow(MISSING)
        repairs = sorted(ref for ref in set(refs) if not repair_inventory.unrelated(conn, ref=ref))
        if not repairs:
            return
        if task_id is not None:
            attach_task(conn, task_id, repairs)
        reason, _ = _current(conn, repairs, generation, None)
    if reason:
        raise errors.NotNow(reason)


def _repair(conn: psycopg.Connection, task: dict) -> bool:
    """Recognize missing links without treating an ordinary task as a health repair."""
    from meta_harness.health import repair_inventory

    if repair_inventory.unrelated(conn, ref=task["external_ref"], task_id=task["id"]):
        return False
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


def sent_retry(task: dict, ref: str) -> None:
    """Bind a checked Send to one ended task and its next attempt. It cannot authorize another issue or retry."""
    permit = authorization.active()
    if not permit or not permit.manual or permit.action != "send":
        raise authorization.Stale()
    with db.session() as conn, conn.transaction():
        permit.require(conn)
        if not permit.run_id:
            return
        keys = conn.execute("SELECT scoped_key FROM planner.health_repair_issue WHERE ref=%s", (ref,)).fetchone()
        if not keys:
            raise authorization.Stale()
        records = decision_store.locked(conn, [keys[0]])
        if len(records) != 1 or records[0].signature != permit.signature or records[0].issue != ref:
            raise authorization.Stale()
        receipt = selection.member(records[0]).model_dump(mode="json")
        receipt.update(
            run=str(permit.run_id), issue=ref, attempt=task["retries"] + 1, task_revision=task["status_revision"]
        )
        saved = conn.execute(
            "UPDATE planner.health_repair_task SET sent_attempt=%s WHERE task_id=%s", (Jsonb(receipt), task["id"])
        )
        if not saved.rowcount:
            raise authorization.Stale()
        result = check(conn, task["id"], task["retries"], task["status_revision"], "retry")
        if result["state"] != "allowed":
            raise errors.NotNow(result.get("reason", CHANGED))


def _sent(
    conn: psycopg.Connection, task: dict, generation: decision_store.Generation, operation: Operation
) -> dict | None:
    if not generation.run_id:
        return None
    row = conn.execute("SELECT sent_attempt FROM planner.health_repair_task WHERE task_id=%s", (task["id"],)).fetchone()
    if not row or not (sent := row[0]) or sent["run"] != str(generation.run_id):
        return None
    if operation == "retry":
        return (
            sent if (sent["attempt"], sent["task_revision"]) == (task["retries"] + 1, task["status_revision"]) else None
        )
    return sent if task["status"] == "queued" and sent["attempt"] == task["retries"] else None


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
    if replay_guard.unguarded(generation):
        return {"state": "held", "reason": CHANGED} if operation == "consume" else {"state": "ordinary"}
    if generation.live not in ("legacy", GENERATION):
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
    sent = _sent(conn, task, generation, operation) if reason == CHANGED else None
    if sent:
        reason, records = _current(conn, refs, generation, now, sent=sent)
    if reason:
        return {"state": "expired" if reason == EXPIRED else "held", "reason": reason}
    try:
        config = settings.current()
        for item in records:
            replace(authorization.retry(item, generation, config), manual=bool(sent)).require(conn)
    except (authorization.Stale, errors.NotThere):
        return {"state": "held", "reason": CHANGED}
    if operation == "retry" and task["status"] == "failed":
        failed = datetime.fromisoformat(task["status_changed_at"])
        if generation.live == "legacy":
            new = any(health_store.seen_after(conn, item.signature, failed) for item in records)
        else:
            new = any(item.decision.last_failure and item.decision.last_failure > failed for item in records)
        if not new:
            return {"state": "held", "reason": "System health needs new evidence before retrying this failed repair."}
    selected = [selection.member(item).model_dump(mode="json") for item in records]
    if generation.run_id:
        for member in selected:
            member["run_id"] = str(generation.run_id)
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
