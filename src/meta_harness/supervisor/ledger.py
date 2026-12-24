"""The record of every remedy applied: a `supervisor.remedy` row and a `remedy_applied` event per try.

Both carry the same fixed record (remedies/__init__.py), with its three sentences, so whoever reads it (a
page, the planner's update, a model) learns why a task was stuck, what was done and what comes next.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from psycopg.rows import dict_row

from meta_harness import db, owners, said
from meta_harness.supervisor import failures

COLUMNS = "task_id, ref, goal_id, situation, remedy, try, of, outcome, because, did, next, error, finding, created_at"
# The remedy the model that reads failures is recorded under (supervisor/loop.py _failure, diagnose.py): its finding is
# what it read the failure as, keyed by the failure's reason (`because`).
DIAGNOSE = "diagnose"

# The moment the record is read as of, None for now (`as_of`).
_until: ContextVar[datetime | None] = ContextVar("the record of remedies as of", default=None)


@contextmanager
def as_of(at: datetime) -> Iterator[None]:
    """Counts and finds, inside, what was on record just before this moment. The Task Manager writes a try down after the
    start it made, so what was left before that start is read without it."""
    token = _until.set(at)
    try:
        yield
    finally:
        _until.reset(token)


def write(record: dict[str, Any]) -> None:
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO supervisor.remedy (task_id, ref, goal_id, situation, remedy, try, of, outcome, because, did, "
            "next, error, finding) VALUES (%(task_id)s, %(ref)s, %(goal_id)s, %(situation)s, %(remedy)s, %(try)s, "
            "%(of)s, %(outcome)s, %(because)s, %(did)s, %(next)s, %(error)s, %(finding)s)",
            {"ref": None, "task_id": None, "finding": None, **record},
        )


def read(
    task_id: str | None = None, goal_id: str | None = None, limit: int = 100, ref: str | None = None
) -> list[dict[str, Any]]:
    """The newest first, for a task, an issue (`ref`), a goal, or every one, of those whoever is asking may
    see: a console user reads the record of their own goals' tasks only."""
    clauses, params = [], []
    if mine := owners.goal_clause("goal_id"):
        clauses.append(mine[0])
        params += mine[1]
    if ref:
        clauses.append("ref = %s")
        params.append(ref)
    if task_id:
        clauses.append("task_id = %s")
        params.append(task_id)
    if goal_id:
        clauses.append("goal_id = %s")
        params.append(goal_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {COLUMNS} FROM supervisor.remedy {where} ORDER BY id DESC LIMIT %s", (*params, limit))
        rows = cur.fetchall()
    for row in rows:
        row["created_at"] = row["created_at"].isoformat()
    return rows


def tries(task_id: str, remedy: str) -> int:
    """How many times the remedy was applied to the task: its tries that did not fail to be applied."""
    with db.session(autocommit=True) as conn:
        found = conn.execute(
            "SELECT count(*) FROM supervisor.remedy WHERE task_id = %s AND remedy = %s AND outcome <> 'failed' "
            "AND created_at < coalesce(%s::timestamptz, 'infinity')",
            (task_id, remedy, _until.get()),
        ).fetchone()
    return int(found[0])


# How many times in a row one of Muxxy's own services may refuse a remedy for a task before the remedy gives
# way to the task's next step.
REFUSALS = 3
# How a refusal by the Task API reads in a failed try's error (tasks.client.TaskApiError): a 4xx answer. A 5xx
# or an outside system's failure is an outage, which is waited out and never counted.
REFUSED = "Task API 4"
# A 409 is the Task API saying the task has moved on since the pass read it: a race, not a refusal.
MOVED_ON = "Task API 409"
# How far back a refusal still counts. A remedy that gave way is tried again after this, so one refused for a
# defect that has since been fixed comes back by itself, and refusals from before a fix never lock it out.
REFUSED_WITHIN_HOURS = 2


def refused_in_a_row(task_id: str, remedy: str) -> int:
    """How many of the remedy's newest tries on the task, in a row and within REFUSED_WITHIN_HOURS, a Muxxy
    service refused, up to one more than REFUSALS. tries() leaves a failed try out, so a remedy that could never
    be applied was tried each hour without end: on 2026-12-05 a raise answered 404 twelve times."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT outcome, error FROM supervisor.remedy WHERE task_id = %s AND remedy = %s "
            "AND created_at > coalesce(%s::timestamptz, now()) - make_interval(hours => %s) "
            "AND created_at < coalesce(%s::timestamptz, 'infinity') ORDER BY id DESC LIMIT %s",
            (task_id, remedy, _until.get(), REFUSED_WITHIN_HOURS, _until.get(), REFUSALS + 1),
        ).fetchall()
    count = 0
    for outcome, error in rows:
        said = str(error or "")
        if outcome != "failed" or not said.startswith(REFUSED) or said.startswith(MOVED_ON):
            break
        count += 1
    return count


def gave_way(task_id: str, remedy: str) -> bool:
    """Whether the remedy was refused REFUSALS times in a row for the task: its next step is taken instead."""
    return refused_in_a_row(task_id, remedy) >= REFUSALS


def applied_within(task_id: str, remedy: str, minutes: int) -> bool:
    """Whether the remedy was applied to the task in the last minutes: its answer may not have reached the
    task's workflow yet."""
    with db.session(autocommit=True) as conn:
        found = conn.execute(
            "SELECT 1 FROM supervisor.remedy WHERE task_id = %s AND remedy = %s AND outcome <> 'failed' "
            "AND created_at > now() - make_interval(mins => %s) LIMIT 1",
            (task_id, remedy, minutes),
        ).fetchone()
    return found is not None


def tries_for_issue(ref: str, remedy: str) -> int:
    """How many times the remedy was tried on the issue, those that failed included: a remedy that keeps
    failing on an issue stops at its limit instead of trying each pass."""
    with db.session(autocommit=True) as conn:
        found = conn.execute(
            "SELECT count(*) FROM supervisor.remedy WHERE ref = %s AND remedy = %s "
            "AND created_at < coalesce(%s::timestamptz, 'infinity')",
            (ref, remedy, _until.get()),
        ).fetchone()
    return int(found[0])


def finding(task_id: str, remedy: str, because: str) -> str | None:
    """What the remedy found for the task the last time it ran on this same reason; None when it has not."""
    with db.session(autocommit=True) as conn:
        found = conn.execute(
            "SELECT finding FROM supervisor.remedy WHERE task_id = %s AND remedy = %s AND because = %s "
            "AND created_at < coalesce(%s::timestamptz, 'infinity') ORDER BY id DESC LIMIT 1",
            (task_id, remedy, because, _until.get()),
        ).fetchone()
    return found[0] if found else None


def reading(task: dict[str, Any]) -> str:
    """What the model that reads failures read the stopped task's failure as (failures.MODEL_READ): its finding for the
    task's current reason (supervisor/loop.py _failure records it). Empty when the rules read the failure alone, or the
    model has not read it yet. The Task Manager and the Task API both read it here, and put it on the task, so every
    reader of the task reads its failure the same way (failures.of)."""
    reason = str(task.get("status_reason") or "")
    if task.get("status") not in ("failed", "review_unresolved") or not reason or failures.of(task).known:
        return ""
    return finding(task["id"], DIAGNOSE, said.capped(reason)) or ""
