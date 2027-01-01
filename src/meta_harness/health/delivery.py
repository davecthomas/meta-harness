"""Deliver committed changes. A lost response must not cause a second event or a second notification."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from meta_harness import db, errors, passes
from meta_harness.events.client import new_event, stable_event_id
from meta_harness.health import decision_store, policy, rules
from meta_harness.health.decisions import GENERATION, Record

KEPT = timedelta(days=7)
AUTOMATIC = "automatic"


def safety(record: Record | None) -> bool:
    """Keep confirmed blocks and critical incidents visible through rollback and reporting gaps."""
    if not record:
        return False
    answer = record.decision
    if answer.status == "unknown":
        answer = answer.last_known
    return bool(
        answer
        and answer.status == "active"
        and (answer.priority == policy.CRITICAL or (answer.priority == rules.HIGH and record.blocked))
    )


def alerts(record: Record) -> Iterator[tuple[UUID, str, str]]:
    """The receipt identities for one decision. A permission group shares its leader's alert."""
    if record.decision.status != "active" or not record.peak:
        return
    action = record.step.action
    if record.step.owner == "person" and action and record.targets()[:1] == (record.key,):
        episode = record.permission_episode if action == "settings" and record.permission_episode else record.episode
        yield episode, action, record.peak
    if record.decision.priority == policy.CRITICAL:
        yield record.episode, "safety", record.peak


def active(
    conn: psycopg.Connection,
    records: dict[str, Record],
    now: datetime,
    *,
    rollback: bool,
) -> dict[tuple[UUID, str, str], Record]:
    """Match receipts to the decisions that still apply, even after a group changes leaders."""
    current = {identity: record for record in records.values() for identity in alerts(record.current(now))}
    if not rollback:
        return current
    # A parallel permission request isn't a legacy ask. Keep an existing repair receipt
    # only while the live list still offers that exact decision on the same issue.
    from meta_harness.health import filing, settings, store
    from meta_harness.planner import actions

    names = {"file": "file_health_issue", "send": actions.SEND_TO_SELF_HEALING}
    if not any(action in names for _, action, _ in current):
        return {identity: record for identity, record in current.items() if identity[1] == "safety"}
    rows = store.listed(conn, now)
    mode = filing.mode(settings.snapshot(conn, lock=False))
    asks = {(ask["signature"], ask["action"]) for ask in actions.for_health(rows, mode)}
    issues = {row["signature"]: (row.get("issue") or {}).get("ref") for row in rows}
    return {
        identity: record
        for identity, record in current.items()
        if identity[1] == "safety"
        or ((record.signature, names.get(identity[1])) in asks and issues.get(record.signature) == record.issue)
    }


def historical(conn: psycopg.Connection, positions: list[int]) -> set[int]:
    """Return only the individual filing events retired by a committed switch."""
    if not positions:
        return set()
    rows = conn.execute("SELECT position FROM planner.health_filed_receipt WHERE position = ANY(%s)", (positions,))
    return {position for (position,) in rows}


class NotKept(errors.OutsideError):
    """The event service answered, and did not say that it kept every event."""


def publish(events: Any) -> None:
    """Send every change the decisions queued. Append outside the transaction. An acknowledgement covers exactly the
    submitted revisions.

    Raises:
        NotKept, remote.Unreachable, remote.Refused: The changes stay queued, and the pass tries again.
    """
    while rows := _queued():
        batch = [
            new_event(
                "health_problem_changed",
                "planner",
                {"signature": signature or f"health-{episode}", "from": "", "state": status, "reason": reason},
                event_id=stable_event_id("health-decision", GENERATION, key, episode, revision),
            )
            for key, episode, revision, status, reason, signature in rows
        ]
        for event in batch:
            # The decisions hear this type too. The pass must know its own, or it could wake itself without end.
            passes.recorded(event)
        positions = events.append(batch)
        if len(positions) != len(batch):
            raise NotKept(
                f"The event service kept {len(positions)} of {len(batch)} changes of System health.",
                "Muxxy sends them again by itself. If this goes on, read the event service's log.",
            )
        with db.session() as conn, conn.cursor() as cur:
            cur.executemany(
                "UPDATE planner.health_transition SET pending=false WHERE generation=%s AND scoped_key=%s "
                "AND episode=%s AND revision=%s",
                [(GENERATION, key, episode, revision) for key, episode, revision, *_ in rows],
            )


def _queued() -> list[tuple[Any, ...]]:
    """The oldest changes that were not sent yet."""
    with db.session() as conn:
        return conn.execute(
            "SELECT t.scoped_key, t.episode, t.revision, t.status, t.reason, d.record->>'signature' "
            "FROM planner.health_transition t JOIN planner.health_generation g ON "
            "(g.live = t.generation OR (g.live = 'legacy' AND g.run_id IS NOT NULL)) "
            "JOIN planner.health_decision d USING (generation, scoped_key) "
            "WHERE t.generation = %s AND t.pending ORDER BY t.occurred_at, t.scoped_key LIMIT 100",
            (GENERATION,),
        ).fetchall()


def notices(conn: psycopg.Connection, who: str, now: datetime) -> list[dict[str, Any]]:
    """Serve each recipient the same notice ID across reloads and regrouping. Never give history a live button."""
    generation = decision_store.generation(conn)
    if generation.live != GENERATION and not generation.rolled_back:
        return []
    rows = conn.execute(
        "SELECT episode, action, peak, occurred_at FROM planner.health_notice "
        "WHERE generation = %s AND suppressed_by IS NULL AND occurred_at > %s AND occurred_at <= %s "
        "ORDER BY occurred_at DESC, episode, action, peak",
        (GENERATION, now - KEPT, now),
    ).fetchall()
    if not rows:
        return []
    current = active(conn, decision_store.load(conn), now, rollback=generation.rolled_back)
    items = []
    for episode, action, peak, at in rows:
        item = current.get((episode, action, peak))
        if not item:
            continue
        if action == "safety":
            title = "System health: critical problem"
            what = "Muxxy lost events." if item.decision.reason == "loss" else "A failure is blocking work."
        else:
            title = "System health needs a decision"
            what = "Check the setting or permission." if action == "settings" else "Review the proposed repair."
        notice = stable_event_id("health-notice", who, episode, action, peak)
        items.append(
            {
                "key": f"health:{notice}",
                "notification_id": notice,
                "kind": "health",
                "at": at.isoformat(),
                "title": title,
                "what": what,
                "notify": True,
                "href": "",
                "to": "/sysadmin/health",
            }
        )
    return items
