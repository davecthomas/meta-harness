"""Compare every Health notice with the candidate decisions, without sending anything.

Every scan starts at the beginning. A lower event position can become visible between
preview and approval. A committed switch retires exact positions, never a high-water mark.
"""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import datetime
from itertools import batched
from uuid import UUID

import psycopg

from meta_harness.events import health_notices
from meta_harness.health import decision_store, delivery, store
from meta_harness.health.decisions import GENERATION, Record

PAGE = 200


def _filings(conn: psycopg.Connection, records: dict[str, Record], now: datetime) -> Iterator[dict]:
    """A saved repair link identifies even an earlier split part. Never assign a shared alias by guesswork."""
    by_signature: dict[str, list[Record]] = defaultdict(list)
    for record in records.values():
        if record.signature:
            by_signature[record.signature].append(record)
    first = decision_store.generation(conn).run_id is None
    after = 0
    while page := health_notices.filed(conn, after, PAGE):
        retired = delivery.historical(conn, [row[0] for row in page])
        links = {
            ref: (key, str(episode))
            for ref, key, episode in conn.execute(
                "SELECT ref, scoped_key, episode FROM planner.health_repair_issue WHERE ref = ANY(%s)",
                ([row[4] for row in page],),
            )
        }
        aliases: dict[str, set[str]] = defaultdict(set)
        for signature, template, moved, *_ in store.by_signatures(conn, sorted({row[3] for row in page})):
            if moved:
                aliases[moved].add(signature)
            if template:
                aliases[template].add(signature)
        for position, event_id, at, signature, ref, actor in page:
            key, episode = links.get(ref, ("", None))
            if not key:
                names = {signature} | aliases[signature]
                candidates = [item for name in names for item in by_signature.get(name, ())]
                matches = [item for item in candidates if ref and item.issue == ref] or candidates
                # The issue in repair_inventory owns any ambiguity and the sysadmin's review.
                # The event position is unambiguous even when no problem survives.
                if len(matches) == 1:
                    item = matches[0]
                    key = item.key
                    if item.opened_at <= at and (not item.issue or item.issue == ref):
                        episode = str(item.episode)
            automatic = actor == delivery.AUTOMATIC
            visible = automatic and position not in retired and now - delivery.KEPT <= at
            yield {
                "id": f"health_issue_filed:{position}",
                "key": key,
                "episode": episode,
                "position": position,
                "event_id": str(event_id),
                "signature": signature,
                "ref": ref,
                "at": at.isoformat(),
                "automatic": automatic,
                "blocked": False,
                "reason": "historical_filing" if first or position in retired else "live_filing",
                "before": "issue_filed" if visible else None,
                "after": "issue_filed" if visible and not first else None,
            }
        after = page[-1][0]


def _notices(conn: psycopg.Connection, records: dict[str, Record], now: datetime) -> Iterator[dict]:
    """Keep matching live notices, including a permission whose first reporter has changed."""
    source = decision_store.generation(conn)
    active = delivery.active(conn, records, now, now, rollback=source.live == GENERATION)
    # Switching forward again cannot revive a receipt that already left the fallback's live list.
    prior = delivery.active(conn, records, now, now, rollback=True) if source.rolled_back else None
    after = (UUID(int=0), "", "")
    while page := conn.execute(
        "SELECT episode, action, peak, scoped_key, generation, occurred_at, suppressed_by "
        "FROM planner.health_notice WHERE (episode, action, peak) > (%s, %s, %s) "
        "ORDER BY episode, action, peak LIMIT %s",
        (*after, PAGE),
    ).fetchall():
        for episode, action, peak, key, generation, occurred, suppressed in page:
            identity = (episode, action, peak)
            record = active.pop(identity, None)
            visible = not suppressed and now - delivery.KEPT < occurred <= now and (prior is None or identity in prior)
            keep = bool(visible and record and (action == "settings" or record.key == key))
            yield {
                "id": f"notice:{episode}:{action}:{peak}",
                "key": key,
                "episode": str(episode),
                "action": action,
                "peak": peak,
                "generation": generation,
                "at": occurred.isoformat(),
                "suppressed_by": str(suppressed) if suppressed else None,
                "blocked": False,
                "reason": "live_alert" if keep else "historical_alert",
                "before": action if visible else None,
                "after": action if keep else None,
            }
        after = page[-1][:3]
    # No prior receipt. A current safety alert must reach a person even during a switch.
    for (episode, action, peak), record in sorted(active.items()):
        yield {
            "id": f"notice:{episode}:{action}:{peak}",
            "key": record.key,
            "episode": str(episode),
            "action": action,
            "peak": peak,
            "blocked": False,
            "reason": "new_safety_alert" if action == "safety" else "replayed_action",
            "before": None,
            "after": action if action == "safety" else None,
        }


def inventory(conn: psycopg.Connection, records: dict[str, Record], now: datetime) -> Iterable[dict]:
    """Read the switch transaction's complete local notice and pending change history."""
    yield from _filings(conn, records, now)
    yield from _notices(conn, records, now)
    after = ("", "", 0)
    while page := conn.execute(
        "SELECT generation, scoped_key, revision, episode, occurred_at FROM planner.health_transition "
        "WHERE pending AND (generation, scoped_key, revision) > (%s, %s, %s) "
        "ORDER BY generation, scoped_key, revision LIMIT %s",
        (*after, PAGE),
    ).fetchall():
        for generation, key, revision, episode, at in page:
            yield {
                "id": f"pending:{generation}:{key}:{revision}",
                "key": key,
                "generation": generation,
                "episode": str(episode),
                "revision": revision,
                "at": at.isoformat(),
                "reason": "historical_change",
                "blocked": False,
                "before": "publish",
                "after": None,
            }
        after = page[-1][:3]


def apply(
    conn: psycopg.Connection,
    run_id: UUID,
    rows: Iterable[dict],
    records: dict[str, Record],
    now: datetime,
    *,
    rollback: bool,
) -> None:
    """Seed receipts inside the switch transaction. Never edit an operator's read history."""
    with conn.cursor() as cur:
        for batch in batched(rows, PAGE):
            if not rollback:
                cur.executemany(
                    "INSERT INTO planner.health_filed_receipt (position, event_id, episode, run_id) "
                    "VALUES (%s, %s, COALESCE((SELECT episode FROM planner.health_repair_issue WHERE ref=%s), "
                    "%s::uuid), %s) ON CONFLICT DO NOTHING",
                    [
                        (row["position"], row["event_id"], row["ref"], row["episode"], run_id)
                        for row in batch
                        if row["reason"] == "historical_filing"
                    ],
                )
            cur.executemany(
                "UPDATE planner.health_transition SET pending=false WHERE pending AND generation=%s "
                "AND scoped_key=%s AND revision=%s AND episode=%s",
                [
                    (row["generation"], row["key"], row["revision"], row["episode"])
                    for row in batch
                    if row["reason"] == "historical_change"
                ],
            )
            cur.executemany(
                "UPDATE planner.health_notice SET generation=%s, suppressed_by=%s "
                "WHERE episode=%s AND action=%s AND peak=%s AND suppressed_by IS NULL",
                [
                    (
                        GENERATION if row["reason"] == "live_alert" else row["generation"],
                        None if row["reason"] == "live_alert" else run_id,
                        row["episode"],
                        row["action"],
                        row["peak"],
                    )
                    for row in batch
                    if row["reason"] in ("historical_alert", "live_alert")
                ],
            )
            cur.executemany(
                "INSERT INTO planner.health_notice (generation, scoped_key, episode, action, peak, occurred_at, "
                "suppressed_by) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                [
                    (
                        GENERATION,
                        row["key"],
                        row["episode"],
                        row["action"],
                        row["peak"],
                        now,
                        None if row["reason"] == "new_safety_alert" else run_id,
                    )
                    for row in batch
                    if row["reason"] in ("replayed_action", "new_safety_alert") and row["key"] in records
                ],
            )
