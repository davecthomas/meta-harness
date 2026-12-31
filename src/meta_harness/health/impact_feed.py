"""Read the task owner's current blocks away from the decision pass."""

from datetime import UTC, datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter

from meta_harness import db, errors
from meta_harness.health import decision_store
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


def collect(tasks: Any) -> None:
    """Record an all-or-nothing read. Do not release a block on a stale revision or failed read."""
    at = datetime.now(UTC)
    try:
        blocks = BLOCKS.validate_python(tasks.health_impact())
        if len({b.task_id for b in blocks}) != len(blocks):
            raise errors.Fault("The task service reported more than one block for a task.")
        with db.session() as conn:
            _, previous = decision_store.owner(conn, SOURCE, at)
            revisions = {b["task_id"]: b["revision"] for b in previous}
            if any(b.revision < revisions.get(b.task_id, 0) for b in blocks):
                raise errors.Fault("The task service returned an older task status.")
            decision_store.snapshot(conn, SOURCE, at, BLOCKS.dump_python(blocks, mode="json"))
    except Exception:
        with db.session() as conn:
            decision_store.snapshot(conn, SOURCE, at, None)
        raise
