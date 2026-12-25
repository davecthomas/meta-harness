"""Starts a stopped task through the task store, checked against the task as it stands when the test calls it."""

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import psycopg

from meta_harness.run_service import task_activities
from meta_harness.stop_steps import stops
from meta_harness.stop_steps.checked import Checked, Seen, check
from meta_harness.tasks import store


def _checked[T](conn: psycopg.Connection, task_id: str, step: str, who: str, write: Callable[[Checked], T]) -> T:
    seen = Seen.of(store.get(conn, task_id))
    with conn.transaction():
        return write(check(conn, task_id, step, who, seen))


def requeue(
    conn: psycopg.Connection,
    task_id: str,
    action: str,
    max_usd: Decimal | None = None,
    actor: str | None = None,
    complexity: str | None = None,
) -> tuple[dict, str]:
    """A person's start of the task."""
    limits = task_activities.limits() if max_usd is not None else None
    return _checked(
        conn, task_id, action, actor or "", lambda start: store.requeue(conn, start, max_usd, complexity, limits)
    )


def drive(
    conn: psycopg.Connection, task_id: str, action: str, why: str, spent_usd: Decimal, **said: Any
) -> tuple[dict, str]:
    """The Task Manager's start of the task."""
    return _checked(conn, task_id, action, stops.MUXXY, lambda start: store.drive(conn, start, why, spent_usd, **said))
