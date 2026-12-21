"""What a comment Muxxy posts under a person's account calls its task or goal (provenance.posted_line): the name every
page shows for it, read when the comment is posted. "" when it cannot be read, and the line then names the id."""

import asyncio
import logging

from psycopg.rows import dict_row

from meta_harness import db, shown, work

log = logging.getLogger(__name__)

# The comment is about a task or a goal Muxxy posts for, whoever owns it, so the read sees every user's rows.
READS = work.Work.for_deployment("name a task or a goal in a tracker comment")


def _read(what: str, ident: str) -> str:
    from meta_harness.planner import store

    with db.session(READS, autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        if what == "task":
            cur.execute("SELECT id, name, title FROM tasks.task WHERE id = %s", (ident,))
        else:
            cur.execute("SELECT title, statement FROM planner.goal WHERE id = %s", (ident,))
        row = cur.fetchone()
    if not row:
        return ""
    if what == "task":
        return shown.task_name(row) if row.get("name") or row.get("title") else ""
    return store.goal_title(row.get("title"), row.get("statement") or "")


async def of(what: str, ident: str) -> str:
    """The name the console shows for the task (what "task") or the goal ("goal"), or "" when it cannot be read."""
    try:
        return await asyncio.to_thread(_read, what, ident)
    except Exception as err:  # noqa: BLE001 - the line names the id instead, which reads as well
        log.info("could not read the name of %s %s for a tracker comment: %s", what, ident, err)
        return ""
