"""The task owner's evidence of blocked work. Only a status writer can supply the operation that failed."""

from datetime import datetime
from typing import Annotated, Any

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import errors
from meta_harness.events.client import Events, stable_event_id
from meta_harness.stop_steps import stops
from meta_harness.supervisor import failures

FailureId = Annotated[str, Field(min_length=1, max_length=512, pattern=r"^[^\s\x00-\x1f]+$")]
ScopedKey = Annotated[str, Field(min_length=1, max_length=1024, pattern=r"^[^\s\x00-\x1f][^\x00-\x1f]*$")]


class ImpactIn(BaseModel):
    """The producer's operation and the task revision it failed on, unchanged across retries."""

    model_config = ConfigDict(extra="forbid", strict=True)
    failure_id: FailureId
    scoped_key: ScopedKey
    cause: str = Field(min_length=1, max_length=128, pattern=r"^[^\s\x00-\x1f]+$")
    attempt: int = Field(ge=0)
    revision: int = Field(ge=0)


def record(
    conn: psycopg.Connection, task: dict[str, Any], stop_id: int | None = None, link: ImpactIn | None = None
) -> None:
    """Keep at most one current block under the status writer's lock, including a wait without a stop.

    A change of words does not end a block. A producer that lacked the operation may supply it later
    on the same block. A released operation can never open another one.
    """
    task_id, attempt, revision = task["id"], task["retries"], task["status_revision"]
    cause = failures.blocking_cause(task, stops.parallel_causes(conn, [task]).get((task_id, revision)))
    if not cause:
        if _release(conn, task_id, revision):
            task["_impact_changed"] = True
        return
    if link and link.cause != cause:
        raise errors.NotNow("The failure does not match the task's cause. Check the task again.")
    failure_id = link.failure_id if link else None
    scoped_key = link.scoped_key if link else None
    with conn.cursor(row_factory=dict_row) as cur:
        previous = (
            cur.execute(
                "SELECT attempt, failure_id, scoped_key, cause FROM tasks.health_impact "
                "WHERE task_id = %s AND released_at IS NULL",
                (task_id,),
            ).fetchone()
            or {}
        )
        task["_impact_changed"] = True
        same = previous.get("attempt") == attempt and previous.get("cause") == cause
        if link and not (same and previous["failure_id"] == failure_id):
            _unused(conn, task_id, link)
        if same and (not link or previous["failure_id"] in (None, failure_id)):
            if link and previous["scoped_key"] not in (None, scoped_key):
                raise errors.NotNow("This failure already names a different problem. Check the task again.")
            cur.execute(
                "UPDATE tasks.health_impact SET revision = %s, stop_id = %s, "
                "failure_id = coalesce(failure_id, %s), scoped_key = coalesce(scoped_key, %s) "
                "WHERE task_id = %s AND released_at IS NULL",
                (revision, stop_id, failure_id, scoped_key, task_id),
            )
            return
        if previous:
            _release(conn, task_id, revision)
        cur.execute(
            "INSERT INTO tasks.health_impact (task_id, attempt, failure_id, scoped_key, cause, stop_id, revision) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (task_id, attempt, failure_id, scoped_key, cause, stop_id, revision),
        )


def _release(conn: psycopg.Connection, task_id: str, revision: int) -> bool:
    """End any current block and keep the revision that ended it."""
    return bool(
        conn.execute(
            "UPDATE tasks.health_impact SET revision = %s, released_at = clock_timestamp() "
            "WHERE task_id = %s AND released_at IS NULL",
            (revision, task_id),
        ).rowcount
    )


def _unused(conn: psycopg.Connection, task_id: str, link: ImpactIn) -> None:
    """A new attempt has a new operation ID, even if its sender fetched a fresh revision."""
    if conn.execute(
        "SELECT 1 FROM tasks.health_impact WHERE task_id = %s AND failure_id = %s",
        (task_id, link.failure_id),
    ).fetchone():
        raise errors.NotNow("This failure no longer blocks the task. Check the task again.")


def tell(events: Events, task: dict[str, Any]) -> None:
    """Wake readers after commit. The event never establishes a block or a recovery."""
    if task.pop("_impact_changed", False):
        revision = task["status_revision"]
        events.emit(
            "task_impact_changed",
            {"revision": revision},
            task_id=task["id"],
            event_id=stable_event_id("task_impact_changed", task["id"], revision),
        )


def between(conn: psycopg.Connection, after: datetime, through: datetime) -> list[dict[str, Any]]:
    """Include blocks that began and ended between two Health passes, even if neither snapshot saw them."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT task_id, attempt, revision, cause, blocked_at, failure_id, scoped_key FROM tasks.health_impact "
            "WHERE blocked_at > %s AND released_at <= %s",
            (after, through),
        ).fetchall()


def current(conn: psycopg.Connection, ids: list[str] | None) -> list[dict[str, Any]]:
    """Read all current blocks, or recheck named tasks including those no longer blocked.

    Start from the tasks, not their links: an old writer or a missing record must not hide a block.
    Only a link for the current attempt, revision and cause can identify the problem.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "SELECT t.id, t.goal_id, t.retries AS attempt, t.status_revision AS revision, "
            "t.status, t.status_changed_at, t.reason_kind, t.reason_facts, t.reason_author, t.waiting_on, t.cancel_requested, "
            "i.failure_id, i.scoped_key, i.cause, i.blocked_at, i.stop_id "
            "FROM tasks.task t LEFT JOIN tasks.health_impact i ON i.task_id = t.id AND i.released_at IS NULL "
            "AND i.attempt = t.retries AND i.revision = t.status_revision WHERE "
            + ("t.id = ANY(%s)" if ids is not None else "t.status = ANY(%s) AND t.reason_kind IS NOT NULL"),
            (ids if ids is not None else list(failures.BLOCKABLE),),
        ).fetchall()
        parallel = stops.parallel_causes(conn, rows)
        result = []
        for row in rows:
            cause = failures.blocking_cause(row, parallel.get((row["id"], row["revision"])))
            if cause or ids is not None:
                linked = cause and row["cause"] == cause
                result.append(
                    {
                        "task_id": row["id"],
                        "goal_id": row["goal_id"],
                        "attempt": row["attempt"],
                        "revision": row["revision"],
                        "cause": cause or None,
                        "blocked_at": (row["blocked_at"] if linked else row["status_changed_at"]) if cause else None,
                        "failure_id": row["failure_id"] if linked else None,
                        "scoped_key": row["scoped_key"] if linked else None,
                        "stop_id": row["stop_id"] if linked else None,
                    }
                )
        return result
