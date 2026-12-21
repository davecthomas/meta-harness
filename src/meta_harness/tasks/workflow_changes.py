"""A run's change to a repo's workflow files waits for a person before it is pushed.

GitHub runs a changed workflow as soon as its branch is pushed, before any review, and it can read the repo's
secrets. So the push itself asks (`code_hosts/github.py`): it keeps the change here and pushes nothing
until a person approved that exact change. The digest names the files' paths, modes and contents, so an
approval never covers what a later run changed. It also names the repo files those workflows run, so a script
they call cannot change after approval.
"""

import unicodedata
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from meta_harness import errors

# The longest change a person is asked to approve. A longer one would be approved unread.
MAX_DIFF_CHARS = 100_000


class ChangeError(errors.NotNow, RuntimeError):
    """An approval that cannot be given. The message says what to do."""


def plainly(diff: str) -> str:
    """The change with each character that shows as nothing, or reorders what is shown, written out: text can
    otherwise read as one thing and run as another."""
    return "".join(
        c
        if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs", "Zl", "Zp")
        else f"\\u{{{ord(c):x}}}"
        for c in diff
    )


def keep(conn: psycopg.Connection, task_id: str, digest: str, run_id: str, files: list[str], diff: str) -> None:
    """Keeps the change a push waits with. The same change kept again keeps its approval."""
    conn.execute(
        "INSERT INTO tasks.workflow_change (task_id, digest, run_id, files, diff) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (task_id, digest) DO UPDATE SET run_id = EXCLUDED.run_id, created_at = now()",
        (task_id, digest, run_id, Jsonb(files), plainly(diff)),
    )


def approved(conn: psycopg.Connection, task_id: str, digest: str) -> bool:
    """Whether a person approved exactly this change of this task."""
    return bool(approver(conn, task_id, digest))


def approver(conn: psycopg.Connection, task_id: str, digest: str) -> str:
    """Who approved exactly this change of this task; "" when nobody has."""
    row = conn.execute(
        "SELECT approved_by FROM tasks.workflow_change WHERE task_id = %s AND digest = %s AND approved_at IS NOT NULL",
        (task_id, digest),
    ).fetchone()
    return str(row[0] or "") if row else ""


def withdraw(conn: psycopg.Connection, task_id: str, digest: str) -> None:
    """Takes back the approval of a change, so it waits for a person again: its approver may no longer give one."""
    conn.execute(
        "UPDATE tasks.workflow_change SET approved_by = NULL, approved_at = NULL WHERE task_id = %s AND digest = %s",
        (task_id, digest),
    )


def diff_of(conn: psycopg.Connection, task_id: str, digest: str) -> str:
    """The whole change kept under this digest; "" for none."""
    row = conn.execute(
        "SELECT diff FROM tasks.workflow_change WHERE task_id = %s AND digest = %s", (task_id, digest)
    ).fetchone()
    return str(row[0]) if row else ""


def waiting(conn: psycopg.Connection, task_id: str) -> dict[str, Any] | None:
    """The change the task's push waits with now: its newest, unless it was approved. None when there is none."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT digest, files, diff, approved_at FROM tasks.workflow_change WHERE task_id = %s "
            "ORDER BY created_at DESC LIMIT 1",
            (task_id,),
        )
        row = cur.fetchone()
    if row is None or row.pop("approved_at") is not None:
        return None
    return row


def approve(conn: psycopg.Connection, task_id: str, digest: str, who: str) -> dict[str, Any]:
    """Records that this person approved the change the task waits with, and queues the word for its workflow.
    Returns the change.

    Raises:
        ChangeError: The task does not wait for it, or waits with another change than the one that was shown.
    """
    with conn.transaction():
        task = conn.execute("SELECT status, waiting_on FROM tasks.task WHERE id = %s FOR UPDATE", (task_id,)).fetchone()
        if task is None or tuple(task) != ("running", "workflow_change"):
            raise ChangeError("the task is not waiting for its workflow change to be approved. Reload the page")
        change = waiting(conn, task_id)
        if change is None or change["digest"] != digest:
            raise ChangeError("the change is not the one that was shown. Reload the page and read it again")
        conn.execute(
            "UPDATE tasks.workflow_change SET approved_by = %s, approved_at = now() WHERE task_id = %s AND digest = %s",
            (who, task_id, digest),
        )
        conn.execute(
            "INSERT INTO tasks.task_message (task_id, body, deliver, actor) VALUES (%s, %s, 'workflow', %s)",
            (task_id, digest, who),
        )
        return change
