"""Match a command to the exact group and decision revisions shown to the caller."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid5

import psycopg
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import errors
from meta_harness.health import causes, decision_store, replay_guard, rules, store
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
    # A rollback choice changes the legacy row version itself, not the parallel decision.
    if command and command.selection and command.selection[0].generation == GENERATION:
        decision_store.invalidate(conn, [item.key for item in command.selection], datetime.now(UTC))


def member(record: Record) -> Member:
    return Member(generation=GENERATION, key=record.key, episode=record.episode, revision=record.revision)


def legacy_member(run_id: UUID, row: dict[str, Any]) -> Member:
    """Bind a rollback press to this run and the exact version of the problem the legacy evaluator showed."""
    signature = row["signature"]
    return Member(
        generation=str(run_id),
        key=signature,
        episode=uuid5(run_id, f"{signature}:{row['first_seen'].isoformat()}"),
        revision=row["revision"],
    )


def _rollback(
    conn: psycopg.Connection, signature: str, selected: list[Member], action: str, run_id: UUID, now: datetime
) -> list[str]:
    """Lock the selected problems by exact signature and recheck the entire legacy card, including quiet choices."""
    keys = [item.key for item in selected]
    if signature not in keys or any(item.generation != str(run_id) for item in selected):
        raise errors.NotNow(CHANGED)
    rows = store.locked_problems(conn, keys, now)
    if selected != [legacy_member(run_id, row) for row in rows]:
        raise errors.NotNow(CHANGED)
    named = next(row for row in rows if row["signature"] == signature)
    members = [signature]
    if causes.shares(named):
        members = causes.members(store.listed(conn, now, quiet=not named["recent"]), signature)
    if sorted(members) != keys:
        raise errors.NotNow(CHANGED)
    button = "file_issue" if action == "file" else action
    for row in rows:
        if not store.applying(row) or (action != "kind" and button not in store.buttons(row)):
            raise errors.NotNow(CHANGED)
    return keys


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
    """Lock in the same order as the writer. Only the original trial accepts unversioned commands."""
    generation = decision_store.generation(conn, lock=True)
    selected = command.selection if command else None
    if replay_guard.unguarded(generation) and selected is None:
        return None
    if not selected or action not in ("file", "send", "dismiss", "undismiss", "kind"):
        raise errors.NotNow(CHANGED)
    selected = sorted(selected, key=lambda item: item.key)
    if generation.live == "legacy" and generation.run_id:
        return _rollback(conn, signature, selected, action, generation.run_id, now or datetime.now(UTC))
    keys = [item.key for item in selected]
    if generation.live != GENERATION or len(keys) != len(set(keys)):
        raise errors.NotNow(CHANGED)
    records = decision_store.locked(conn, keys)
    at = now or datetime.now(UTC)
    if len(records) != len(keys) or not any(item.signature == signature for item in records):
        raise errors.NotNow(CHANGED)
    if selected != [member(item) for item in records]:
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
