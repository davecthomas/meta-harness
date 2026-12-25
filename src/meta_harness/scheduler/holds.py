"""Why each queued task waits: the scheduler's record of the tasks it holds.

An admission pass holds a queued task for one of a few reasons, each with a kind a page can act on without
reading the reason's words:

- `goal_budget`: its goal has spent to its blocking line, or is stopped by its budget
- `goal_status`: its goal is paused, planning or closed
- `goal_parallel`: its goal already runs its own parallel limit
- `system_parallel`: as many sandboxes are alive as the task policy's max_parallel allows, and nothing else holds the
  task: a pass looks at it last. detail.sandboxes is that limit. The name is older than the slots once kept for
  System health's goals, and means the deployment's limit
- `goal_unread`: its goal could not be read, so whether it may start is not known
- `repo_area`: another task holds its repo area, in any goal: it is writing its change there, or its pull request
  there is open (admission.has_open_pull_request). detail.goals names each holder's goal, and
  detail.pull_requests each open pull request
- `issue`: its issue, read again before the task starts, holds it: somebody moved the issue, the goal's access does not
  reach a workflow file it names, or it could not be read (planner/refresh.py). The reason says which
- `kill_switch`, `draining`: no task may start
- `start_failed`: its RunTask workflow did not start
- `outside`: a system outside Muxxy that its run needs is down (meta_harness/outside.py); detail.system names
  it, and the reason is the one sentence a person reads about it. Nothing is spent on a run into an outage

Each pass saves what it found (`save`): one row per held task, with when the task began waiting for that reason
and when a pass last looked. A task that starts, or is no longer queued, loses its row. The rows survive a
restart, so a restart records no `task_held` event again. The Task API serves a task's row as its `held`
(`get`, `for_tasks`), read here because the table is the scheduler's.
"""

from dataclasses import dataclass, field
from typing import Any, LiteralString

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, said

KINDS = (
    "goal_budget",
    "goal_status",
    "goal_parallel",
    # Every sandbox slot is in use (max_parallel). The name is older than the slots, and kept, since saved holds,
    # task_held events and the console read it.
    "system_parallel",
    "goal_unread",
    "repo_area",
    "issue",
    "kill_switch",
    "draining",
    "start_failed",
    "outside",
)


@dataclass
class Hold:
    """Why an admission pass did not start a task. detail names what a page links to: goal_id, the tasks
    holding the places (holders), the paths two tasks share (paths), a goal's status, the holders' goals (goals)
    and open pull requests (pull_requests)."""

    kind: str
    reason: str
    detail: dict[str, Any] = field(default_factory=dict)


def save(held: dict[str, Hold]) -> list[str]:
    """Save one pass's holds: every task the pass did not start, with why. Any other task loses its row: it
    started, or is queued no longer. Returns the tasks whose reason is new or changed, for task_held."""
    with db.session(autocommit=True) as conn, conn.transaction():
        return save_in(conn, held)


def save_in(conn: psycopg.Connection, held: dict[str, Hold]) -> list[str]:
    """`save`, in the caller's transaction, for a pass that records more beside its holds."""
    changed: list[str] = []
    known = {
        row[0]: row[1] for row in conn.execute("SELECT task_id, reason FROM scheduler.task_hold FOR UPDATE").fetchall()
    }
    gone = [task_id for task_id in known if task_id not in held]
    if gone:
        conn.execute("DELETE FROM scheduler.task_hold WHERE task_id = ANY(%s)", (gone,))
    for task_id, hold in held.items():
        if known.get(task_id) == hold.reason:
            conn.execute("UPDATE scheduler.task_hold SET last_checked = now() WHERE task_id = %s", (task_id,))
            continue
        conn.execute(
            "INSERT INTO scheduler.task_hold (task_id, kind, reason, detail) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (task_id) DO UPDATE SET kind = EXCLUDED.kind, reason = EXCLUDED.reason, "
            "detail = EXCLUDED.detail, since = now(), last_checked = now()",
            (task_id, hold.kind, hold.reason, Jsonb(hold.detail)),
        )
        changed.append(task_id)
    return changed


def for_tasks(conn: psycopg.Connection, task_ids: list[str]) -> dict[str, dict]:
    """Each of these tasks' hold as the Task API serves it: {reason, kind, since, last_checked, detail}. A task
    with none is left out. An unreadable table reads as no holds: a task's page still shows the task."""
    if not task_ids:
        return {}
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT task_id, reason, kind, since, last_checked, detail FROM scheduler.task_hold "
                "WHERE task_id = ANY(%s)",
                (task_ids,),
            )
            rows = cur.fetchall()
    except psycopg.Error:
        return {}
    return {
        row["task_id"]: {
            "reason": row["reason"],
            "kind": row["kind"],
            "since": row["since"].isoformat(),
            "last_checked": row["last_checked"].isoformat(),
            "detail": row["detail"],
            **whose(row["kind"], row["detail"] or {}),
            # The hold as a person reads it, at every voice, with the reason above as its raw (said.py WAITS).
            "said": said.waits_served(
                row["reason"], row["kind"], row["detail"] or {}, whose(row["kind"], row["detail"] or {})["restarting"]
            ),
        }
        for row in rows
    }


# The holds a person lifts, and the move that does it: a goal's budget is its owner's to raise at every level of
# autonomy (a spend limit is a hard cap), and a goal that is not running is its owner's to resume or approve. The
# kill switch is a person's too, from the banner that says why. Every other hold lifts by itself.
LIFTED_BY = {"goal_budget": "raise_goal_budget", "goal_status": "open_goal", "kill_switch": None}


def whose(kind: str, detail: dict[str, Any]) -> dict[str, Any]:
    """Whose a hold is to lift: `yours` when a person lifts it, `move` the move that does it (None when the
    page's banner holds it), and `restarting` for a goal starting again, which lifts by itself in a moment."""
    restarting = kind == "goal_status" and detail.get("status") == "active"
    yours = kind in LIFTED_BY and not restarting
    return {"yours": yours, "move": LIFTED_BY.get(kind) if yours else None, "restarting": restarting}


def get(conn: psycopg.Connection, task_id: str) -> dict | None:
    return for_tasks(conn, [task_id]).get(task_id)


# The columns of a hold that another package's query joins: the query puts this where the table's name would be, and
# each name in it stays when the table changes.
HOLDS_TO_JOIN: LiteralString = "SELECT task_id, kind FROM scheduler.task_hold"
