"""The one status a task shows, on every page.

A task's stored status says little alone: a running task may be in review, held for budget, or finishing its
step because its goal was paused. Each page once worked the label out by its own rule, so a paused goal's
Board said Paused, its Table said Blocked and the task's page said "Blocked until" an issue that had closed
(2026-12-05). `of_task` decides it once, from the task as the Task API serves it and its goal's status. It is
worked out on each read and never saved, so it cannot go stale. The console draws the name it returns
(`console/src/components/status.ts` holds each name's label) and adds only Needs you, from the list of needs.
"""

import logging
from typing import Any

import psycopg
from psycopg.rows import tuple_row

log = logging.getLogger(__name__)

# The kind a task's status records while it holds because its goal is paused (said.py paused_with_goal).
PAUSED_KIND = "paused_with_goal"
# The kinds recorded for a running task after its pull request merged: it waits for the default branch's checks,
# or a fix runs for ones that failed there.
AFTER_MERGE = ("merge_checks_waiting", "merge_checks_fixing")
# Statuses of a task that is over, which nothing else changes the look of.
OVER = ("closed", "canceled", "failed")
# What a running task that holds waits for, by its `waiting_on`. A budget hold has two: Muxxy raising it, or a person.
WAITS = {"review": "review_window", "operator_review": "person_reviewing", "workflow_change": "needs_approval"}

# Every name `of_task` can return beyond a task's own statuses, for the test that each has a label.
NAMES = (
    "waits_outside",
    "paused_with_goal",
    "pausing",
    "raising_budget",
    "needs_budget",
    "merged",
    "in_review",
    *WAITS.values(),
)


def held_outside(task: dict[str, Any]) -> bool:
    """Whether a system outside Muxxy holds the task: its standing's owner, or a queued task's hold."""
    standing = task.get("standing") or {}
    if standing.get("outside") or standing.get("owner") == "outside":
        return True
    return task.get("status") == "queued" and (task.get("held") or {}).get("kind") == "outside"


def waiting(task: dict[str, Any]) -> str | None:
    """What a running task that holds waits for, and so who acts; None when it holds for nothing."""
    waits = task.get("waiting_on")
    if waits == "budget":
        raising = ((task.get("budget_request") or {}).get("manager") or {}).get("raising")
        return "raising_budget" if raising else "needs_budget"
    return WAITS.get(str(waits or ""))


def of_task(task: dict[str, Any], goal_status: str | None = None) -> str:
    """The status the task shows. goal_status: its goal's, None for a task with no goal or a goal not read.

    In order: work an outside system holds says that; a task that is over says how it ended; one holding for its
    goal's pause is Paused; in a paused goal one that has not started is Paused too; a running task says what it
    waits for, then that its pull request merged, then that it is in review; a coding run in a paused goal is
    Pausing, since it stops after its step; anything else shows its own status."""
    status = str(task.get("status") or "")
    if held_outside(task):
        return "waits_outside"
    if status in OVER:
        return status
    if task.get("reason_kind") == PAUSED_KIND:
        return "paused_with_goal"
    paused = goal_status == "paused"
    if paused and status in ("queued", "blocked"):
        return "paused_with_goal"
    if status != "running":
        return status
    if waits := waiting(task):
        return waits
    if task.get("reason_kind") in AFTER_MERGE:
        return "merged"
    if task.get("pr_url"):
        return "in_review"
    return "pausing" if paused else "running"


def goal_statuses(conn: psycopg.Connection, goal_ids: list[str]) -> dict[str, str]:
    """Each of these goals' status, read from the planner's table at the moment of the read: a pause shows on
    the next read of any of its tasks, with no pass to wait for. An unreadable table answers nothing, so each
    task shows its own status, and the failure is logged for System health."""
    ids = sorted({goal_id for goal_id in goal_ids if goal_id})
    if not ids:
        return {}
    try:
        with conn.transaction(), conn.cursor(row_factory=tuple_row) as cur:
            rows = cur.execute("SELECT id, status FROM planner.goal WHERE id = ANY(%s)", (ids,)).fetchall()
    except psycopg.Error as err:
        log.warning("could not read the goals' statuses for their tasks' status: %s", err, extra={"problem": "work"})
        return {}
    return {row[0]: row[1] for row in rows}


def goal_autonomies(conn: psycopg.Connection, goal_ids: list[str]) -> dict[str, str]:
    """Each of these goals' level of autonomy, for a read to say a task's sentences as its goal's level asks
    (said.served). An unreadable table answers nothing, so each task reads as at Standard."""
    ids = sorted({goal_id for goal_id in goal_ids if goal_id})
    if not ids:
        return {}
    try:
        with conn.transaction(), conn.cursor(row_factory=tuple_row) as cur:
            rows = cur.execute("SELECT id, autonomy FROM planner.goal WHERE id = ANY(%s)", (ids,)).fetchall()
    except psycopg.Error as err:
        log.warning("could not read the goals' levels for their tasks' sentences: %s", err, extra={"problem": "work"})
        return {}
    return {row[0]: str(row[1] or "") for row in rows}


def mark(conn: psycopg.Connection, tasks: list[dict[str, Any]]) -> None:
    """Give each task its `shown`. Call it last: it reads the task's `held`, `standing` and `budget_request`."""
    goals = goal_statuses(conn, [str(task.get("goal_id") or "") for task in tasks])
    for task in tasks:
        task["shown"] = of_task(task, goals.get(str(task.get("goal_id") or "")))
