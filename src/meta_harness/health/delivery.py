"""Deliver committed changes. A lost response must not cause a second event or a second notification."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from meta_harness import db
from meta_harness.events.client import new_event, stable_event_id
from meta_harness.health import decision_store
from meta_harness.health.decisions import GENERATION, Record

KEPT = timedelta(days=7)
AUTOMATIC = "automatic"


def alerts(record: Record) -> Iterator[tuple[UUID, str, str]]:
    """The receipt identities for one decision. A permission group shares its leader's alert."""
    if record.decision.status != "active" or not record.peak:
        return
    action = record.step.action
    if record.step.owner == "person" and action and record.targets()[:1] == (record.key,):
        episode = record.permission_episode if action == "settings" and record.permission_episode else record.episode
        yield episode, action, record.peak
    if record.decision.priority == "critical":
        yield record.episode, "safety", record.peak


def active(
    records: dict[str, Record], now: datetime, completed_at: datetime | None
) -> dict[tuple[UUID, str, str], Record]:
    """Match receipts to the decisions that still apply, even after a group changes leaders."""
    return {identity: record for record in records.values() for identity in alerts(record.current(now, completed_at))}


def historical(conn: psycopg.Connection, positions: list[int]) -> set[int]:
    """Return only the individual filing events retired by a committed switch."""
    if not positions:
        return set()
    rows = conn.execute("SELECT position FROM planner.health_filed_receipt WHERE position = ANY(%s)", (positions,))
    return {position for (position,) in rows}


def publish(events: Any) -> None:
    """Append outside the transaction. An acknowledgement covers exactly the submitted revisions."""
    with db.session() as conn:
        rows = conn.execute(
            "SELECT t.scoped_key, t.episode, t.revision, t.status, t.reason, d.record->>'signature' "
            "FROM planner.health_transition t JOIN planner.health_generation g ON g.live = t.generation "
            "JOIN planner.health_decision d USING (generation, scoped_key) "
            "WHERE t.generation = %s AND t.pending ORDER BY t.occurred_at, t.scoped_key LIMIT 100",
            (GENERATION,),
        ).fetchall()
    if not rows:
        return
    batch = [
        new_event(
            "health_problem_changed",
            "planner",
            {"signature": signature or f"health-{episode}", "from": "", "state": status, "reason": reason},
            event_id=stable_event_id("health-decision", GENERATION, key, episode, revision),
        )
        for key, episode, revision, status, reason, signature in rows
    ]
    positions = events.append(batch)
    if len(positions) != len(batch):
        return
    with db.session() as conn, conn.cursor() as cur:
        cur.executemany(
            "UPDATE planner.health_transition SET pending=false WHERE generation=%s AND scoped_key=%s "
            "AND episode=%s AND revision=%s",
            [(GENERATION, key, episode, revision) for key, episode, revision, *_ in rows],
        )


def notices(conn: psycopg.Connection, who: str, now: datetime) -> list[dict[str, Any]]:
    """Serve each recipient the same notice ID across reloads and regrouping. Never give history a live button."""
    generation = decision_store.generation(conn)
    if generation.live != GENERATION and not (generation.live == "legacy" and generation.run_id):
        return []
    rows = conn.execute(
        "SELECT episode, action, peak, occurred_at FROM planner.health_notice "
        "WHERE generation = %s AND suppressed_by IS NULL AND occurred_at > %s AND occurred_at <= %s "
        "ORDER BY occurred_at DESC, episode, action, peak",
        (GENERATION, now - KEPT, now),
    ).fetchall()
    if not rows:
        return []
    current = active(decision_store.load(conn), now, generation.completed_at)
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
