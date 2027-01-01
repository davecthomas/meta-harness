"""Read the task owner's current blocks away from the decision pass."""

from datetime import UTC, datetime
from typing import Any

import psycopg
from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter

from meta_harness import db, errors
from meta_harness.health import decision_store, feeds
from meta_harness.tasks import health_impact
from meta_harness.tasks.health_impact import FailureId, ScopedKey


class Block(BaseModel):
    """Only a matching operation and scope link a task. An unlinked block still needs a decision."""

    task_id: str = Field(min_length=1)
    attempt: int = Field(ge=0, strict=True)
    revision: int = Field(ge=0, strict=True)
    cause: str = Field(min_length=1)
    blocked_at: AwareDatetime
    failure_id: FailureId | None = None
    scoped_key: ScopedKey | None = None

    @property
    def key(self) -> str:
        return self.scoped_key if self.scoped_key and self.failure_id else f"unlinked:{self.task_id}"


BLOCKS = TypeAdapter(list[Block])
SOURCE = "task impact"


def current(conn: psycopg.Connection) -> list[Block]:
    """Recheck the owner's live rows in the same snapshot as a comparison or switch."""
    return BLOCKS.validate_python(health_impact.current(conn, None))


def collect(events: Any, tasks: Any) -> None:
    """Record an all-or-nothing read. Do not release a block on a stale revision or failed read."""
    at = datetime.now(UTC)
    try:
        blocks = sorted(BLOCKS.validate_python(tasks.health_impact()), key=lambda b: b.task_id)
        if len({b.task_id for b in blocks}) != len(blocks):
            raise errors.Fault("The task service reported more than one block for a task.")
        with db.session() as conn:
            _, previous = decision_store.owner(conn, SOURCE, at)
            revisions = {b["task_id"]: b["revision"] for b in previous}
            if any(b.revision < revisions.get(b.task_id, 0) for b in blocks):
                raise errors.Fault("The task service returned an older task status.")
            changed = decision_store.snapshot(conn, SOURCE, at, BLOCKS.dump_python(blocks, mode="json"))
    except Exception:
        with db.session() as conn:
            changed = decision_store.snapshot(conn, SOURCE, at, None)
        if changed:
            feeds.changed(events, feeds.IMPACT)
        raise
    if changed:
        feeds.changed(events, feeds.IMPACT)
