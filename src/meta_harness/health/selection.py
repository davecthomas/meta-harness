"""Match a command to the exact group and decision revisions shown to the caller."""

from datetime import UTC, datetime
from uuid import UUID

import psycopg
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import errors
from meta_harness.health import decision_store, rules
from meta_harness.health.decisions import GENERATION, Record

CHANGED = "This problem changed. Reload System health and check the current action."


class Member(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    generation: str
    key: str
    episode: UUID
    revision: int = Field(gt=0, strict=True)


class Command(BaseModel):
    selection: list[Member] | None = None


def consume(conn: psycopg.Connection, command: Command | None) -> None:
    """Invalidate every selected member in the same transaction as the operator's choice."""
    if command and command.selection:
        decision_store.invalidate(conn, [item.key for item in command.selection], datetime.now(UTC))


def member(record: Record) -> Member:
    return Member(generation=GENERATION, key=record.key, episode=record.episode, revision=record.revision)


def allows(record: Record, action: str) -> bool:
    """A selection identifies the displayed decision. It is never itself authority to do the work."""
    if not record.signature or record.ambiguous:
        return False
    if action == "undismiss":
        return record.dismissed
    if record.decision.status != "active" or record.dismissed:
        return False
    if action == "kind":
        return record.kind in rules.KINDS
    return action == "dismiss" or (
        record.step.owner == "person" and record.step.action == action and action in ("file", "send")
    )


def require(
    conn: psycopg.Connection, signature: str, command: Command | None, action: str, *, now: datetime | None = None
) -> list[str] | None:
    """Lock in the same order as the writer. None means an unversioned command while legacy is live."""
    generation = decision_store.generation(conn, lock=True)
    selected = command.selection if command else None
    if generation.live == "legacy" and selected is None:
        return None
    if not selected or generation.live != GENERATION:
        raise errors.NotNow(CHANGED)
    keys = sorted(item.key for item in selected)
    if len(keys) != len(set(keys)):
        raise errors.NotNow(CHANGED)
    records = decision_store.locked(conn, keys)
    at = now or datetime.now(UTC)
    if len(records) != len(keys) or not any(item.signature == signature for item in records):
        raise errors.NotNow(CHANGED)
    if sorted(selected, key=lambda item: item.key) != [member(item) for item in records]:
        raise errors.NotNow(CHANGED)
    for item in records:
        current = item.current(at, generation.completed_at)
        if current.targets() != tuple(keys) or current.decision.status == "unknown" or not allows(current, action):
            raise errors.NotNow(CHANGED)
    if action in ("file", "send") and len(records) != 1:
        raise errors.NotNow(CHANGED)
    signatures = sorted({r.signature for r in records})
    if not decision_store.covers_signatures(conn, signatures, keys):
        raise errors.NotNow(CHANGED)
    return signatures
