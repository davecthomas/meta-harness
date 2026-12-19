"""What the sysadmin sees of every user: who they are and how much they use, and none of their work's content.

    GET /v1/sysadmin/users    each user with their sign-in, goals, tasks, spend, keys and GitHub connection,
                              the sysadmin goals' own line (System), and how full the deployment's
                              sandboxes are

The sysadmin console is for the person who runs the deployment (docs/technical-design.md, "Users"). The edge lets only
a sysadmin reach these paths, and this service holds the same rule. A user's goals and tasks are counted here
and never listed: their statements, plans and events stay the user's own.
"""

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI
from psycopg.rows import dict_row

from meta_harness.work import Work
from meta_harness import auth, owners, shown
from meta_harness.config import kinds
from meta_harness.planner import store

# A task in the Running stage, as the Board and the Tasks page count it (shown.py).
RUNNING = shown.stage_sql([shown.RUNNING], "task")

STATS = """
SELECT u.email,
       CASE WHEN u.role = 'user' AND u.muxxy_dev THEN 'muxxy_dev' ELSE u.role END AS role,
       u.status,
       u.invited_at,
       u.last_sign_in_at,
       COALESCE(g.goals, 0) AS goals,
       COALESCE(g.open_goals, 0) AS open_goals,
       COALESCE(t.tasks, 0) AS tasks,
       COALESCE(t.running, 0) AS running_tasks,
       COALESCE(c.usd, 0) AS spent_usd,
       COALESCE(k.providers, '{}') AS key_providers,
       gh.login AS github_login
FROM planner.console_user u
LEFT JOIN (
    SELECT lower(COALESCE(owner, created_by)) AS email,
           count(*) AS goals,
           count(*) FILTER (WHERE status = ANY(%(open)s)) AS open_goals
    FROM planner.goal WHERE audience IS DISTINCT FROM 'sysadmin' GROUP BY 1
) g ON g.email = u.email
LEFT JOIN (
    SELECT lower(COALESCE(goal.owner, goal.created_by)) AS email,
           count(*) AS tasks,
           count(*) FILTER (WHERE RUNNING_STAGE) AS running
    FROM tasks.task task JOIN planner.goal goal ON goal.id = task.goal_id
    WHERE goal.audience IS DISTINCT FROM 'sysadmin' GROUP BY 1
) t ON t.email = u.email
LEFT JOIN (
    SELECT lower(operator) AS email, sum(usd) AS usd FROM costs.daily_cost WHERE operator <> '' GROUP BY 1
) c ON c.email = u.email
LEFT JOIN (
    SELECT email, array_agg(provider ORDER BY provider) AS providers FROM planner.user_key GROUP BY 1
) k ON k.email = u.email
LEFT JOIN planner.github_connection gh ON lower(gh.identity) = u.email
ORDER BY u.status = 'deprovisioned', COALESCE(c.usd, 0) DESC, u.email
""".replace("RUNNING_STAGE", RUNNING)


def users(conn: Any) -> list[dict[str, Any]]:
    """Each console user with what they have used, most spend first, deprovisioned users last."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(STATS, {"open": list(store.OPEN_GOAL_STATUSES)})
        rows = cur.fetchall()
    return [
        {
            "email": row["email"],
            "role": row["role"],
            "status": row["status"],
            "invited_at": row["invited_at"].isoformat() if row["invited_at"] else None,
            "last_sign_in_at": row["last_sign_in_at"].isoformat() if row["last_sign_in_at"] else None,
            "goals": int(row["goals"]),
            "open_goals": int(row["open_goals"]),
            "tasks": int(row["tasks"]),
            "running_tasks": int(row["running_tasks"]),
            "spent_usd": f"{row['spent_usd']:.2f}",
            "key_providers": list(row["key_providers"] or []),
            "github_login": row["github_login"],
        }
        for row in rows
    ]


# The sysadmin goals' line: Muxxy's own work on its problems, which counts toward no user (owners.py). Its spend
# is what the costs record for the operator `system`.
SYSTEM_STATS = """
SELECT (SELECT count(*) FROM planner.goal WHERE audience = 'sysadmin') AS goals,
       (SELECT count(*) FROM planner.goal WHERE audience = 'sysadmin'
            AND status = ANY(%(open)s)) AS open_goals,
       (SELECT count(*) FROM tasks.task task JOIN planner.goal goal ON goal.id = task.goal_id
            WHERE goal.audience = 'sysadmin') AS tasks,
       (SELECT count(*) FROM tasks.task task JOIN planner.goal goal ON goal.id = task.goal_id
            WHERE goal.audience = 'sysadmin' AND RUNNING_STAGE) AS running_tasks,
       (SELECT COALESCE(sum(usd), 0) FROM costs.daily_cost WHERE lower(operator) = %(system)s) AS spent_usd
""".replace("RUNNING_STAGE", RUNNING)


def system(conn: Any) -> dict[str, Any]:
    """The System line: the sysadmin goals' goals, tasks and spend, apart from every user's."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(SYSTEM_STATS, {"open": list(store.OPEN_GOAL_STATUSES), "system": owners.SYSTEM})
        row = cur.fetchone()
    return {
        "goals": int(row["goals"]),
        "open_goals": int(row["open_goals"]),
        "tasks": int(row["tasks"]),
        "running_tasks": int(row["running_tasks"]),
        "spent_usd": f"{row['spent_usd']:.2f}",
    }


def capacity(conn: Any) -> dict[str, Any]:
    """How full the deployment is: the sandboxes in use, the most it runs at once, and the tasks waiting only
    for a free one. A sysadmin reads from these whether the limit is too low (docs/technical-design.md, "Users").

    sandboxes is None when the deployment sets no ceiling, as on a laptop, or sets one that cannot be read: the
    scheduler reports that setting itself.
    """
    in_use = conn.execute("SELECT count(DISTINCT task_id) FROM scheduler.repo_area_lock").fetchone()[0]
    # Tasks waiting for max_parallel (system_parallel, the hold's older name): they wait only for a free sandbox.
    waiting = conn.execute("SELECT count(*) FROM scheduler.task_hold WHERE kind = 'system_parallel'").fetchone()[0]
    try:
        ceiling = kinds.sandbox_ceiling()
    except Exception:  # noqa: BLE001 - the scheduler stops on a bad value and names it
        ceiling = None
    return {"sandboxes_in_use": int(in_use), "sandboxes": ceiling, "waiting_for_sandbox": int(waiting)}


def register(app: FastAPI, operator: Callable[..., str]) -> None:
    """Adds the sysadmin routes. The edge lets only a sysadmin reach them; admin_only holds the rule here too."""

    @app.get("/v1/sysadmin/users", dependencies=[Depends(auth.admin_only)])
    def user_statistics(who: str = Depends(operator)) -> dict:
        """Each user with their last sign-in, how many goals and tasks they have, what their work has spent,
        which providers they have a key for and their GitHub login. Counts only: nothing of a user's work. Read as
        the deployment, past each user's row rules: a sysadmin counts every user's work, and reads none of it."""
        with (
            Work.for_deployment("the sysadmin's counts of each user's work").run(),
            app.state.pool.connection() as conn,
        ):
            found = users(conn)
            own = system(conn)
            full = capacity(conn)
        active = [u for u in found if u["status"] != "deprovisioned"]
        return {
            "users": found,
            # Muxxy's own work on its problems, on a line of its own: it is no user's.
            "system": own,
            "totals": {
                "users": len(active),
                "signed_in": sum(1 for u in active if u["last_sign_in_at"]),
                "open_goals": sum(u["open_goals"] for u in [*found, own]),
                "running_tasks": sum(u["running_tasks"] for u in [*found, own]),
                "spent_usd": f"{sum(float(u['spent_usd']) for u in [*found, own]):.2f}",
            },
            "capacity": full,
        }
