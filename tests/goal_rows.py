"""A goal row written straight to the database, for a test that needs a goal and none of the planner's API.

One place writes it, so a rule on planner.goal reaches every such test at once: an active goal has an approved
plan (the goal_active_has_plan constraint, docs/technical-design.md, "Creating a goal").
"""

import uuid
from typing import Any

import psycopg
from psycopg import sql


def insert(
    conn: psycopg.Connection,
    by: str,
    *,
    goal_id: str | None = None,
    status: str = "active",
    repos: list[str] | None = None,
    label: str | None = "",
    statement: str = "Work.",
    on_conflict: bool = False,
    **columns: Any,
) -> str:
    """Writes a goal made by `by`, who owns it too, and returns its id. label: "" for a fresh one, None for none.
    columns: any other column of planner.goal, by name, such as audience, autonomy, title or source. An active
    goal's plan is approved. owner=None leaves the owner column empty, as for a goal from before owners."""
    goal_id = goal_id or f"g-{uuid.uuid4().hex[:12]}"
    values: dict[str, Any] = {
        "id": goal_id,
        "created_by": by,
        "statement": statement,
        "repos": repos or ["davecthomas/meta-harness"],
        "label": f"mh:test-{uuid.uuid4().hex[:6]}" if label == "" else label,
        "modality": "fix",
        "modality_source": "operator",
        "status": status,
        **columns,
    }
    values.setdefault("owner", by)
    if values["owner"] is None:
        del values["owner"]
    if status == "active":
        values.setdefault("plan_approved_at", sql.SQL("now()"))
    names = sql.SQL(", ").join(sql.Identifier(name) for name in values)
    slots = sql.SQL(", ").join(v if isinstance(v, sql.Composable) else sql.Placeholder() for v in values.values())
    query = sql.SQL("INSERT INTO planner.goal ({}) VALUES ({})").format(names, slots)
    if on_conflict:
        query += sql.SQL(" ON CONFLICT DO NOTHING")
    conn.execute(query, [v for v in values.values() if not isinstance(v, sql.Composable)])
    return goal_id
