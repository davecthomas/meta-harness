"""System health's own goals, made for one problem each before the Self-healing system goal fixed its issues
(docs/technical-design.md).

No code makes one any more: the Self-healing system preset (planner/self_healing.py) is the one code that makes a
goal owned by `system`. A System health goal still open runs to its end as any goal does, and this module serves
it. Its owner is `system` and its audience `sysadmin`, so only a sysadmin sees it, its tasks, events and costs
(owners.py). Its source names `system_health` and the problem's signature, which is how its page finds the
problem's row, and how the planner keeps why it refused the goal's plan on that row.
"""

from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import db, owners
from meta_harness.health import presentation, rules

# SOURCE: the first entry of a System health goal's source; the second is the problem's signature.
from meta_harness.health.store import SOURCE, WEEK


def signature_of(goal: dict[str, Any]) -> str | None:
    """The signature of the problem a System health goal was made for, or None for any other goal."""
    source = goal.get("source") or []
    if not owners.for_sysadmin(goal) or len(source) < 2 or source[0] != SOURCE:
        return None
    return str(source[1])


def plan_refused(goal_id: str, reason: str) -> bool:
    """Keeps why the planner refused a System health goal's plan on the problem the goal fixes (`fix_error`), before
    the planner cancels the goal. verifying.follow_tasks then moves the problem back to filed, and the Health page
    shows the reason. Returns whether a fixing problem holds the goal."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "UPDATE planner.health_problem SET fix_error = %s, updated_at = now() WHERE goal_id = %s AND state = %s "
            "RETURNING signature",
            (reason, goal_id, rules.FIXING),
        ).fetchone()
    return row is not None


def problem_for(conn: psycopg.Connection, goal: dict[str, Any], now: datetime | None = None) -> dict[str, Any] | None:
    """The row of the problem a System health goal was made for, as its page shows it above the board: its
    signature, service, message, kind, priority and state, how many times it was logged in the last week and
    when first and last. None for any other goal, and for a problem forgotten after a quiet week."""
    signature = signature_of(goal)
    if signature is None:
        return None
    since = (now or datetime.now(UTC)) - WEEK
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT p.signature, p.service, p.level, p.message, p.kind, p.priority, p.state, p.first_seen, "
            "p.last_seen, COALESCE((SELECT sum(s.count) FROM planner.health_sighting s "
            "WHERE s.signature = p.signature AND s.at >= %s), 0) AS week_count "
            "FROM planner.health_problem p WHERE p.signature = %s",
            (since, signature),
        )
        row = cur.fetchone()
    if row is None:
        return None
    displayed = presentation.listed(conn, [row], now=now)
    matches = [item for item in displayed if item["signature"] == signature]
    if len(matches) != 1:
        return None
    current = matches[0]
    fields = ("priority", "freshness", "freshness_reason", "valid_until", "selection")
    return {
        **row,
        **{name: current[name] for name in fields if name in current},
        "week_count": int(row["week_count"]),
        "first_seen": row["first_seen"].isoformat(),
        "last_seen": row["last_seen"].isoformat(),
    }
