"""Account for every stored problem and every request shown by either Health reader."""

from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime
from hashlib import sha256
from typing import Any

import psycopg
from psycopg.rows import dict_row
from pydantic_core import to_json

from meta_harness.health import causes, deploys, impact_feed, legacy_sources, presentation, rules, store
from meta_harness.health.decisions import Record
from meta_harness.planner import actions


def _sources(conn: psycopg.Connection) -> Iterator[dict[str, Any]]:
    """Include quiet choices and both old names. Resolving a link to its newest file loses siblings."""
    with conn.cursor(row_factory=dict_row) as cur:
        last = None
        while True:
            page = cur.execute(
                "SELECT signature, template_signature, split_from, kind_chosen, kind_chosen_by, "
                "dismissed_at, dismissed_by, dismissed_until, dismissed_reason, sent_at, "
                "issue_ref, goal_id, fix_task_id, summary IS NOT NULL AS has_summary, summary_at, "
                "filing_since FROM planner.health_problem WHERE (%s::text IS NULL OR signature > %s) "
                "ORDER BY signature LIMIT %s",
                (last, last, store.PAGE),
            ).fetchall()
            yield from page
            if len(page) < store.PAGE:
                return
            last = page[-1]["signature"]


def _asks(rows: list[dict[str, Any]], mode: str) -> dict[tuple[str, str], list[str]]:
    """Keep grouped requests separate from the cards that led to them."""
    found: dict[tuple[str, str], list[str]] = defaultdict(list)
    for ask in actions.for_health(rows, mode):
        selection = ask.get("selection") or ()
        found[ask["signature"], ask["action"]].extend(m["key"] for m in selection)
    return found


def _pages(row: dict, records: dict[str, Record]) -> list[str]:
    """The hourly warning lists only the slowest pages. Do not retire it if any page is unnamed."""
    keys = [f"GET {route}" for route in legacy_sources.pages(row)]
    if any(key not in records or records[key].kind != "latency" for key in keys):
        return []
    return keys


def _restarts(conn: psycopg.Connection, now: datetime) -> set[str]:
    """Recheck the sightings. A stale deploy classification alone cannot retire a problem."""
    windows = deploys.windows(conn, now - store.WEEK)
    return {
        signature
        for signature, seen in store._sightings(conn, now - store.WEEK).items()
        if not deploys.outside(seen, windows)
    }


def inventory(
    conn: psycopg.Connection,
    records: dict[str, Record],
    rows: dict[str, dict[str, Any]],
    visible: list[dict[str, Any]],
    mode: str,
    *,
    now: datetime,
    rollback: bool = False,
) -> Iterator[dict[str, Any]]:
    """List each change in the direction the operator will apply it."""
    safety = presentation.safety_rows(records)
    if rollback:
        # Check the writer's rows too. A decision missing entirely cannot report its own absence.
        for block in impact_feed.current(conn):
            card = safety.get(block.key)
            if not card or not card["applies"] or block.task_id not in card["blocked"]:
                yield {
                    "id": f"block:{block.task_id}",
                    "key": block.key,
                    "before": "blocked",
                    "after": None,
                    "reason": "missing_block",
                    "blocked": True,
                }
    visible_signatures = {row["signature"] for row in visible}
    scopes: dict[str, list[str]] = defaultdict(list)
    for key, record in sorted(records.items()):
        if record.signature:
            scopes[record.signature].append(key)
        step = record.step.action if record.step.owner == "person" else None
        legacy = record.prior_ask if record.signature in visible_signatures else None
        card = safety.get(key)
        lost = bool(rollback and record.blocked and (not card or not card["applies"]))
        yield {
            "id": f"decision:{key}",
            "key": key,
            "episode": str(record.episode),
            "revision": record.revision,
            "before": step if rollback else legacy,
            "after": legacy if rollback else step,
            "status": record.decision.status,
            "reason": "missing_block" if lost else record.decision.reason,
            "blocked": lost or record.decision.status == "unknown",
            "safety": card["priority"] if card else None,
            "tasks": list(record.blocked),
            "members": list(record.members),
        }

    restarts = _restarts(conn, now)
    aliases: dict[str, list[str]] = defaultdict(list)
    seen = set()
    accounted = set()
    for source in _sources(conn):
        signature = source["signature"]
        seen.add(signature)
        for alias in {source["split_from"], source["template_signature"]} - {None, "", signature}:
            aliases[alias].append(signature)
        row = rows.get(signature)
        keys = scopes.get(signature, [])
        links = [source[name] for name in ("issue_ref", "goal_id", "fix_task_id") if source[name]]
        separate = links or source["kind_chosen"] or source["dismissed_at"]
        pages = _pages(row, records) if row and not keys and not separate else []
        if pages:
            keys = scopes[signature] = pages
        check = legacy_sources.check(row) if row and not keys and not separate else None
        if check and check in records and records[check].kind == "event":
            keys = scopes[signature] = [check]
        restart = bool(row and not keys and not separate and row["kind"] == rules.DEPLOY and signature in restarts)
        missing = not row or not (keys or restart)
        if not missing:
            accounted.add(signature)
        state = row["state"] if row else None
        statuses = ["excluded"] if restart else sorted({records[k].decision.status for k in keys})
        reason = "superseded" if pages and not rollback else "linked"
        if restart:
            reason = "deploy"
        yield {
            "id": f"problem:{signature}",
            "key": keys[0] if len(keys) == 1 else "",
            "scopes": keys,
            "links": links,
            "before": statuses if rollback else state,
            "after": state if rollback else statuses,
            "reason": "missing_decision" if missing else reason,
            "blocked": missing or source["filing_since"] is not None,
            # Bind approval to the operator's exact choice without copying names or free text.
            "version": sha256(to_json(source)).hexdigest(),
        }
        if source["has_summary"]:
            members = sorted(causes.members(list(rows.values()), signature))
            shared = len(members) > 1 and all(scopes.get(member) for member in members)
            superseded = not rollback and shared and not links and state in (rules.SEEN, rules.DISMISSED)
            yield {
                "id": f"summary:{signature}",
                "key": signature,
                "members": members,
                "before": "summary",
                "after": "shared" if superseded else "summary",
                "reason": "superseded" if superseded else "retained",
                "blocked": missing,
            }
    for signature in sorted(rows.keys() - seen):
        yield {
            "id": f"problem:{signature}",
            "key": signature,
            "before": rows[signature]["state"],
            "after": None,
            "reason": "missing_source",
            "blocked": True,
        }
    for alias, targets in sorted(aliases.items()):
        # A name can be an exact match today as well as an older name for other rows.
        members = sorted({*targets, alias} if alias in seen else targets)
        yield {
            "id": f"alias:{alias}",
            "key": alias,
            "members": members,
            "before": alias,
            "after": members[0] if len(members) == 1 else None,
            "reason": "shared_alias" if len(members) > 1 else "linked",
            "blocked": not accounted.issuperset(members),
        }
    old = _asks(visible, mode)
    new = _asks(presentation.projected(records, rows), mode)
    if rollback:
        old, new = new, old
    for identity in sorted(old.keys() | new.keys()):
        signature, action = identity
        yield {
            "id": f"ask:{action}:{signature}",
            "key": signature,
            "before": action if identity in old else None,
            "after": action if identity in new else None,
            "members": sorted((old if rollback else new).get(identity, [])),
            "reason": "current" if identity in new else "removed",
            "blocked": False,
        }
