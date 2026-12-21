"""The commits Muxxy itself pushed to its own repo's pull requests, each with the commit it built on (`tasks.pushed`).

An approval holds through Muxxy's own updates and through nobody else's, and a Muxxy dev's change is whoever pushed to
its branch too. A commit's name or its trailers prove nothing, since anyone can write them. So Muxxy keeps each push
as it makes it, and a commit these do not lead back from is someone else's.
"""

import psycopg

from meta_harness import db
from meta_harness.work import Work

KEEPS = Work.for_deployment("the commits Muxxy pushes to its own repo")
# What a branch's first push built on: the base, which every change starts from.
NEW_BRANCH = ""


def keep(conn: psycopg.Connection, task_id: str, head: str, before: str) -> None:
    """Keeps one push of Muxxy's. before: the commit the branch had, NEW_BRANCH when it was new."""
    if not task_id or not head or head == before:
        return
    with db.step_as(conn, KEEPS):
        conn.execute(
            "INSERT INTO tasks.pushed (task_id, head_sha, before_sha) VALUES (%s, %s, %s) "
            "ON CONFLICT (task_id, head_sha) DO NOTHING",
            (task_id, head, before),
        )


def of(conn: psycopg.Connection, task_id: str) -> dict[str, str]:
    """The task's pushes, the newest first: each commit pushed, with the one it built on."""
    with db.step_as(conn, KEEPS):
        rows = conn.execute(
            "SELECT head_sha, before_sha FROM tasks.pushed WHERE task_id = %s ORDER BY pushed_at DESC, head_sha",
            (task_id,),
        ).fetchall()
    return {str(head): str(before) for head, before in rows}


def leads(pushed: dict[str, str], since: str, head: str) -> bool:
    """Whether Muxxy's pushes alone lead from one commit to another. since: NEW_BRANCH for the branch's start."""
    seen: set[str] = set()
    while head != since:
        if head in seen or head not in pushed:
            return False
        seen.add(head)
        head = pushed[head]
    return True
