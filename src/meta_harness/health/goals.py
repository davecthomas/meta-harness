"""Sysadmin goals: the goals Muxxy makes to fix a problem it logged (docs/specs/system-health.md).

A sysadmin goal holds one issue, the problem's, picked by ref. Its owner is `system`, a name no console user can
have, and its audience is `sysadmin`, so only a sysadmin sees it, its tasks, events and costs (owners.py). The
deployment's own keys pay for it, as they do for an admin's work (planner/user_keys_api.py). Its source names
`system_health` and the problem's signature, which is how its page finds the problem's row.

Only this code makes one: no console field or API route takes an audience from a person. What starts one, by a
sysadmin's button or by itself, is the caller's to decide.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import owners
from meta_harness.health.store import WEEK
from meta_harness.planner import store

# The first entry of a sysadmin goal's source; the second is the problem's signature.
SOURCE = "system_health"
# The levels of autonomy a sysadmin goal may take. full and yolo hand a workflow change to another model's
# review instead of a person (tasks/workflow_changes.py), so they are refused.
AUTONOMY = ("ask", "standard")


@dataclass
class Settings:
    """What a sysadmin goal is made with: the System health settings' repo, goal budget, autonomy and merging."""

    repo: str
    max_usd: Decimal
    autonomy: str = "standard"
    auto_merge: bool = False
    budget_mode: str = "block"
    # The tracker the problem's issue is in. None: GitHub.
    tracker: str | None = None
    # What the goal tells that tracker, such as its Jira project and the issue's assignee. None: nothing.
    tracker_settings: dict[str, Any] | None = None


def signature_of(goal: dict[str, Any]) -> str | None:
    """The signature of the problem a sysadmin goal was made for, or None for any other goal."""
    source = goal.get("source") or []
    if not owners.for_sysadmin(goal) or len(source) < 2 or source[0] != SOURCE:
        return None
    return str(source[1])


def create(
    conn: psycopg.Connection,
    signature: str,
    ref: str,
    settings: Settings,
    events: Any = None,
    start: bool = True,
) -> dict[str, Any]:
    """Makes the sysadmin goal for one problem and its issue, and returns it. events: where goal_created and
    issue_added go, as for a goal a person makes; None records nothing.

    Raises:
        store.GoalError: The problem is not kept, the autonomy is one a sysadmin goal may not take, or the
            issue is another goal's. The message says what to do.
    """
    if settings.autonomy not in AUTONOMY:
        raise store.GoalError(
            f"a sysadmin goal's autonomy is one of {', '.join(AUTONOMY)}, not {settings.autonomy!r}: full and yolo "
            "let a model approve a workflow change. Set autonomy to standard under Configuration, System health"
        )
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT message, service FROM planner.health_problem WHERE signature = %s", (signature,))
        problem = cur.fetchone()
    if problem is None:
        raise store.GoalError(
            f"no problem has the signature {signature!r}: it was forgotten after a quiet week, or never seen. "
            "Start a fix from a problem the Health page lists"
        )
    message = " ".join(str(problem["message"]).split())
    new = store.NewGoal(
        statement=f"Fix the problem the {problem['service']} logged: {message[:3500]}",
        repos=[settings.repo],
        label=None,
        auto_merge=settings.auto_merge,
        max_usd=settings.max_usd,
        start=start,
        title=f"Fix: {message[:74]}" if len(message) <= 74 else f"Fix: {message[:73]}…",
        budget_mode=settings.budget_mode,
        tracker=settings.tracker,
        tracker_settings=settings.tracker_settings,
        source=[SOURCE, signature],
        audience=owners.SYSADMIN,
    )
    with conn.transaction():
        goal = store.create(conn, owners.SYSTEM, new)
        # The level is set apart from merging: a sysadmin goal at standard may still merge by itself when the
        # auto_merge setting says so, which store.update would tie to full.
        conn.execute("UPDATE planner.goal SET autonomy = %s WHERE id = %s", (settings.autonomy, goal["id"]))
        held = store.add_refs(conn, goal["id"], [(ref, settings.repo)])
        goal = {**goal, "autonomy": settings.autonomy}
    if events is not None:
        events.emit(
            "goal_created",
            {
                "goal_id": goal["id"],
                "title": goal["title"],
                "statement": goal["statement"],
                "repos": goal["repos"],
                "label": goal["label"],
                "modality": goal["modality"],
                "auto_merge": goal["auto_merge"],
                "strict_issues": goal["strict_issues"],
                "tracker": goal["tracker"],
                "tracker_settings": goal["tracker_settings"],
                "start": start,
            },
            actor=owners.SYSTEM,
        )
        for added in held:
            events.emit(
                "issue_added", {"ref": added, "goal_id": goal["id"]}, actor=owners.SYSTEM, tags={"goal_id": goal["id"]}
            )
    return goal


def problem_for(conn: psycopg.Connection, goal: dict[str, Any], now: datetime | None = None) -> dict[str, Any] | None:
    """The row of the problem a sysadmin goal was made for, as its page shows it above the board: its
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
    return {
        **row,
        "week_count": int(row["week_count"]),
        "first_seen": row["first_seen"].isoformat(),
        "last_seen": row["last_seen"].isoformat(),
    }
