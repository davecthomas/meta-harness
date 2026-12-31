"""Keep each paid call and its answer on the decision that selected the problem."""

from typing import Any

import psycopg

from meta_harness import db
from meta_harness.health import authorization, decisions, selection, store


def identity(permit: authorization.Permit) -> dict[str, Any]:
    """Keep the original revision for history. Filing can follow assessment at a later revision."""
    if not permit.record:
        return {}
    return {**selection.member(permit.record).model_dump(mode="json"), "action": permit.action}


def matches(permit: authorization.Permit, kept: dict[str, Any] | None) -> bool:
    """An answer belongs to one scope and episode, even if its signature survives a switch."""
    if not permit.record:
        return True
    return bool(kept and kept.get("generation") == decisions.GENERATION and permit.matches(kept))


def require(conn: psycopg.Connection, permit: authorization.Permit) -> None:
    """Lock the decision through a local write. A signature-only result cannot serve two scopes."""
    try:
        permit.require(conn)
    except store.NotFound as err:
        raise authorization.Stale() from err
    record = permit.record
    if not record:
        return
    if (
        record.members != (record.key,)
        or conn.execute(
            "SELECT 1 FROM planner.health_decision WHERE generation = %s AND record->>'signature' = %s "
            "AND scoped_key <> %s LIMIT 1",
            (decisions.GENERATION, permit.signature, record.key),
        ).fetchone()
    ):
        raise authorization.Stale()


def check(permit: authorization.Permit) -> None:
    """Release the locks before waiting for a model or a writing pass."""
    with db.session() as conn:
        require(conn, permit)
