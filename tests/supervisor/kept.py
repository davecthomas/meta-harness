"""Tasks as the database keeps them, for a test of what the Task Manager saves of a stopped one: it reads the task's own
row and its stop, which the fake Task API of test_loop.py does not write."""

import uuid
from decimal import Decimal
from typing import Any

import psycopg

from meta_harness import db
from meta_harness.stop_steps.checked import Seen, check
from meta_harness.stop_steps.stops import MUXXY, Commits
from meta_harness.tasks import store


def _new(conn: psycopg.Connection, **fields: Any) -> str:
    """A running task's id."""
    named = {"external_ref": f"ref-{uuid.uuid4().hex[:10]}", "repo": "o/r", **fields}
    plain = {"task_type": "bug", "priority": 2, "title": "Fix it", "description": "Broken.", "acceptance_checks": ["t"]}
    task_id = store.create(conn, "planner", store.NewTask(**{**plain, **named}), internal=True)[0]["id"]
    store.set_status(conn, task_id, "running")
    return task_id


def keep(task: dict[str, Any]) -> None:
    """Writes a stopped task of the fake Task API as the database keeps it, with its stop."""
    with db.connect(autocommit=True) as conn:
        named = {name: task[name] for name in ("external_ref", "repo", "goal_id") if task.get(name)}
        task_id = _new(conn, **named)
        conn.execute("UPDATE tasks.task SET id = %s WHERE id = %s", (task["id"], task_id))
        said = {name: task[name] for name in ("reason_kind", "reason_facts") if name in task}
        store.set_status(conn, task["id"], task["status"], task["status_reason"], **said)
        store.set_waits_on(conn, task["id"], task.get("waits_on"))


class KeptTasks:
    """The Task API over the database, for the tasks a test made through it."""

    def __init__(self) -> None:
        self.ids: list[str] = []
        self.driven: list[tuple[str, str]] = []

    def stopped(
        self, reason_kind: str, reason: str = "", facts: dict[str, Any] | None = None, pr_url: str = "", **fields: Any
    ) -> str:
        """A task that failed for this, or whose review ended on it when it has a pull request."""
        with db.connect(autocommit=True) as conn:
            task_id = _new(conn, **fields)
            if pr_url:
                store.set_status(conn, task_id, "running", pr_url=pr_url, head_sha="abc")
            said = {"reason_kind": reason_kind, "reason_facts": facts or {}}
            status, pull = ("review_unresolved", Commits("abc", "abc")) if pr_url else ("failed", None)
            store.set_status(conn, task_id, status, reason or f"it met {reason_kind}", pull=pull, **said)
        self.ids.append(task_id)
        return task_id

    def get(self, task_id: str) -> dict[str, Any]:
        with db.connect(autocommit=True) as conn:
            return store.get(conn, task_id)

    def page(
        self,
        statuses: list[str] | None = None,
        goal_id: str | None = None,
        limit: int = 25,
        offset: int = 0,
        brief: bool = False,
        pr: bool | None = None,
    ) -> dict[str, Any]:
        found = [task for task in map(self.get, self.ids) if not statuses or task["status"] in statuses]
        return {"tasks": found[offset : offset + limit], "total": len(found)}

    def drive(
        self,
        task_id: str,
        action: str,
        why: str,
        spent_usd: str,
        counted: bool = True,
        complexity: str | None = None,
        after_restart: bool = False,
        seen: Seen | None = None,
    ) -> dict[str, Any]:
        """Sends the task on from where the caller saw it, or from where it is when they name nothing."""
        self.driven.append((task_id, action))
        with db.connect() as conn:
            start = check(conn, task_id, action, MUXXY, seen or Seen.of(store.get(conn, task_id)))
            return store.drive(conn, start, why, Decimal(spent_usd), counted, complexity, after_restart)[0]
