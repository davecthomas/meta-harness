"""Deliver committed changes. A lost response must not cause a second event or a second notification."""

from datetime import datetime, timedelta
from typing import Any

import psycopg

from meta_harness import db
from meta_harness.events.client import new_event, stable_event_id
from meta_harness.health import decision_store
from meta_harness.health.decisions import GENERATION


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
    if generation.live != GENERATION:
        return []
    rows = conn.execute(
        "SELECT scoped_key, episode, action, peak, occurred_at FROM planner.health_notice "
        "WHERE generation = %s AND occurred_at > %s AND occurred_at <= %s ORDER BY occurred_at DESC LIMIT 200",
        (GENERATION, now - timedelta(days=7), now),
    ).fetchall()
    if not rows:
        return []
    records = decision_store.load(conn)
    permissions = {
        r.permission_episode: r
        for r in records.values()
        if r.permission_episode and r.step.action == "settings" and r.members[:1] == (r.key,)
    }
    items = []
    for key, episode, action, peak, at in rows:
        record = permissions.get(episode) if action == "settings" else records.get(key)
        if not record or (action != "settings" and record.episode != episode):
            continue
        item = record.current(now, generation.completed_at)
        if item.peak != peak or item.decision.status != "active":
            continue
        if action == "safety":
            if item.decision.priority != "critical":
                continue
            title = "System health: critical problem"
            what = "Muxxy lost events." if item.decision.reason == "loss" else "A failure is blocking work."
        else:
            if item.step.owner != "person" or item.step.action != action:
                continue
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
