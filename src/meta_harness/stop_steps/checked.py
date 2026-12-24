"""The check of every start of a task, made under the task's lock (docs/specs/actions-that-fix-the-cause.md, One home).

A start is asked for from a task as somebody read it, and the task may have moved since: another press, a step of the
Task Manager's or a split of its issue. So whoever starts it says what they read (`Seen`), and `check` reads the task
again with its row locked and refuses when the two differ. Its answer, a `Checked`, is what the store's starts take, and
nothing else makes one, so no start skips the check. It is never sent over HTTP: a service sends what it saw, and the
Task API makes the `Checked`.

It says nothing yet about which steps the table offers. That is a later part of the spec."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from datetime import datetime
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

from meta_harness import errors
from meta_harness.stop_steps import stops

CHANGED = "The task changed after it was read, so nothing was started. Reload the page to see where it stands now."
SPLITTING = (
    "Muxxy is splitting its issue into smaller ones, so nothing was started. Reload the page once the split ends."
)
# What only `check` has, so only it makes a Checked.
_CHECK = object()


class NotOffered(errors.NotNow):
    """A start that is refused, since the task is not as it was when the start was asked for. next: the steps a person
    has now, as an answer carries them (errors.body). None when nobody has worked them out."""

    def __init__(self, what: str, task_id: str) -> None:
        super().__init__(what)
        self.task_id = task_id
        self.next: list[dict[str, str]] | None = None


@dataclass(frozen=True)
class Seen:
    """What somebody read of a task before they start it or end it: which go at the work it is on, and why it stands
    where it does. Each value changes only when something moves the task or gives another reason for where it is. No read
    changes one, and neither does what is kept beside the task: its issue's text, the issues it waits for, where its
    pull request stands or a note on its stop."""

    status: str | None = None
    status_changed_at: datetime | None = None
    retries: int = 0
    pr_url: str | None = None
    reason_kind: str | None = None
    status_reason: str | None = None

    @classmethod
    def of(cls, task: Mapping[str, Any]) -> Seen:
        """What this row of the task says, from the store or as the Task API serves it."""
        since = task.get("status_changed_at")
        return cls(
            status=task.get("status"),
            status_changed_at=datetime.fromisoformat(since) if isinstance(since, str) else since,
            retries=int(task.get("retries") or 0),
            pr_url=task.get("pr_url") or None,
            reason_kind=task.get("reason_kind") or None,
            status_reason=task.get("status_reason") or None,
        )

    def moved(self, now: Seen) -> bool:
        """Whether the task has left the go it was on, or taken another status or pull request. A new reason for where it
        stands is no move: a running task gives one at each step."""
        return (self.status, self.status_changed_at, self.retries, self.pr_url) != (
            now.status,
            now.status_changed_at,
            now.retries,
            now.pr_url,
        )

    def sent(self) -> dict[str, Any]:
        """As one service sends it to another."""
        since = self.status_changed_at
        return {each.name: getattr(self, each.name) for each in fields(self)} | {
            "status_changed_at": since.isoformat() if since else None
        }


@dataclass(frozen=True)
class Checked:
    """A start that `check` allowed. step: the step, or the Task API's request that stands for several (steps.py). who:
    whoever starts it. row: the task under its lock, just before the start."""

    step: str
    who: str
    row: dict[str, Any]
    made_by: object = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.made_by is not _CHECK:
            raise errors.Fault("Only stop_steps.checked.check makes a Checked. Call it in the transaction that starts")

    @property
    def task_id(self) -> str:
        """The task's id."""
        return self.row["id"]


def check(conn: psycopg.Connection, task_id: str, step: str, who: str, seen: Seen) -> Checked:
    """Locks the task until the caller's transaction ends and says that it may start: it is as the caller saw it, and
    nobody is splitting its issue.

    Raises:
        NotOffered: The task or its stop changed since, or a split of its issue is under way.
        store.NotFound: There is no such task.
    """
    from meta_harness.tasks import store

    if conn.autocommit and conn.info.transaction_status == TransactionStatus.IDLE:
        # The lock would end with this statement, before anything is written.
        raise errors.Fault("A start is checked inside the transaction that saves it. Open one first")
    row = store.held_to_start(conn, task_id)
    if row is None:
        raise store.NotFound(task_id)
    if Seen.of(row) != seen:
        raise NotOffered(CHANGED, task_id)
    if stops.being_split(conn, task_id):
        raise NotOffered(SPLITTING, task_id)
    return Checked(step, who, row, _CHECK)
