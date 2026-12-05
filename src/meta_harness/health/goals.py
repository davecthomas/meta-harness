"""Sysadmin goals: the goals Muxxy makes to fix a problem it logged (docs/specs/system-health.md).

A sysadmin goal holds one issue, the problem's, picked by ref. Its owner is `system`, a name no console user can
have, and its audience is `sysadmin`, so only a sysadmin sees it, its tasks, events and costs (owners.py). The
deployment's own keys pay for it, as they do for an admin's work (planner/user_keys_api.py). Its source names
`system_health` and the problem's signature, which is how its page finds the problem's row.

Only this code makes one: no console field or API route takes an audience from a person. What starts one, by a
sysadmin's button or by itself, is the caller's to decide, and so are the month's budget (`monthly_budget`) and
the starts a day (`starts_per_day`), which limit starting one, not making it (story 7).

It goes to the repo the deployment runs from, takes the task policy's `max_goal_usd` as its budget under the
budget policy, and works at System health's `level`. Whether its pull request merges by itself follows that level,
as for any goal (`planner.store.MERGES_ITSELF`).
"""

from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import owners
from meta_harness.health.settings import Settings, off_saying

# SOURCE: the first entry of a sysadmin goal's source; the second is the problem's signature.
from meta_harness.health.store import SOURCE, WEEK
from meta_harness.config import kinds
from meta_harness.config import store as config_store
from meta_harness.planner import store
from meta_harness.trackers.base import ASSIGNEE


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
    """Makes the sysadmin goal for one problem and its issue, at the System health settings' level and
    tracker, in the repo the deployment runs from and with the task policy's goal budget, and returns it. events: where goal_created and issue_added go, as for a goal a
    person makes; None records nothing.

    Raises:
        store.GoalError: System health is off, the registry does not hold the repo the deployment
            runs from, the level is not one goals use, the problem is not kept, or the issue is another goal's. The message says what to do.
    """
    if not settings.enabled:
        raise store.GoalError(f"System health is off, so no sysadmin goal starts: {off_saying(settings.off_because)}")
    if not settings.repo.strip():
        raise store.GoalError(
            "the repo this deployment runs from is not registered, so System health has no repo for its fixes. "
            "Register it under Repos"
        )
    if settings.level not in store.SYSADMIN_AUTONOMY:
        raise store.GoalError(
            f"a sysadmin goal's level is one of {', '.join(store.SYSADMIN_AUTONOMY)}, not {settings.level!r}: full "
            "and yolo let a model approve a workflow change. Set the level under Configuration, System health"
        )
    if settings.level not in kinds.autonomy_modes(config_store.current_document("task_policy")):
        raise store.GoalError(
            f"the task policy does not offer the level {settings.level}. Set the level under Configuration, System health"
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
    # What a goal tells its tracker: the project its issues are in, and who they are assigned to, since the
    # owner, system, has no tracker account. The issue type is the tracker's own setting for the project.
    told = {key: value for key, value in (("project", settings.project), (ASSIGNEE, settings.assignee)) if value}
    new = store.NewGoal(
        statement=f"Fix the problem the {problem['service']} logged: {message[:3500]}",
        repos=[settings.repo],
        label=None,
        auto_merge=False,
        max_usd=config_store.goal_spend_ceiling(),
        start=start,
        title=f"Fix: {message[:74]}" if len(message) <= 74 else f"Fix: {message[:73]}…",
        budget_mode="block",
        tracker=settings.tracker or None,
        tracker_settings=told or None,
        source=[SOURCE, signature],
        audience=owners.SYSADMIN,
    )
    with conn.transaction():
        goal = store.create(conn, owners.SYSTEM, new)
        goal, _ = store.update(conn, goal["id"], autonomy=settings.level)
        held = store.add_refs(conn, goal["id"], [(ref, settings.repo)])
    if events is not None:
        announce(events, goal, held)
    return goal


def announce(events: Any, goal: dict[str, Any], held: list[str]) -> None:
    """Records a sysadmin goal's making, as for a goal a person makes: goal_created, and issue_added for each issue
    it took. A caller that makes the goal inside a transaction of its own records it once that commits."""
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
            # A goal made not started is paused (store.create).
            "start": goal["status"] != "paused",
        },
        actor=owners.SYSTEM,
    )
    for added in held:
        events.emit(
            "issue_added", {"ref": added, "goal_id": goal["id"]}, actor=owners.SYSTEM, tags={"goal_id": goal["id"]}
        )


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
