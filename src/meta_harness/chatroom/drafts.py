"""What the ADR agent wrote for the decision form, and what it is writing now (chatroom/decisions.py).

An ask is one row. It is `writing` from the moment the owner asks, then `written` with the answer, or `failed` with
the reason. The caller owns the transaction and holds the room's lock (store.lock) for each change.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import uuid4

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import call_provenance, errors, inbound

# Longer than an ask can take (model.WRITE). One still being written after this was cut off by a restart.
CUT_OFF = timedelta(minutes=6)
RESTARTED = "Muxxy restarted while the ADR agent was writing. Ask it again."
BUSY = "The ADR agent is still writing this decision. Wait for it to finish."
SAVED = "This decision was saved already."
UNWRITTEN = "The ADR agent has not written this decision. Ask it first."


@dataclass(frozen=True)
class Form:
    """What a post's form has so far. draft: the last answer. writing: whether another one is on its way. failed: why
    the last ask gave none."""

    draft: dict[str, Any] | None = None
    writing: bool = False
    failed: str | None = None


def _rows(conn: Connection, query: Any, *args: object) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(query, args).fetchall()


def shown(draft: dict[str, Any]) -> dict[str, Any]:
    """A written draft as the form reads it, with the model call that wrote it."""
    return {"id": draft["id"], **draft["answer"], "provenance": call_provenance.shown(draft["made_by"])}


def form(conn: Connection, owner: str, entry_id: str) -> Form:
    """The asks for a decision on this post since the last one it was saved as."""
    asks = _rows(
        conn,
        "SELECT * FROM chatroom.chat_draft WHERE owner = %s AND entry_id = %s AND started_at > coalesce(("
        "SELECT max(started_at) FROM chatroom.chat_draft WHERE owner = %s AND entry_id = %s AND saved_as IS NOT NULL"
        "), '-infinity') ORDER BY started_at DESC, id",
        owner,
        entry_id,
        owner,
        entry_id,
    )
    if not asks:
        return Form()
    return Form(
        draft=next((ask for ask in asks if ask["state"] == "written"), None),
        writing=asks[0]["state"] == "writing",
        failed=asks[0]["problem"] or None,
    )


def asked(conn: Connection, owner: str, request_id: str) -> bool:
    """Whether this ask was taken already, so the same one sent again makes no second call."""
    return bool(
        conn.execute(
            "SELECT 1 FROM chatroom.chat_draft WHERE owner = %s AND request_id = %s", (owner, request_id)
        ).fetchone()
    )


def begin(conn: Connection, owner: str, entry_id: str, request_id: str, note: str) -> str:
    """Keeps an ask before the model is called, and returns its id.

    Raises:
        errors.NotNow: The ADR agent is still writing for this post."""
    end_cut_off(conn, owner)
    draft_id = uuid4().hex
    made = conn.execute(
        "INSERT INTO chatroom.chat_draft (owner, id, entry_id, request_id, note) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT DO NOTHING",
        (owner, draft_id, entry_id, request_id, note),
    )
    if not made.rowcount:
        raise errors.NotNow(BUSY)
    return draft_id


def finish(conn: Connection, owner: str, draft_id: str, answer: dict[str, Any], made_by: dict[str, Any]) -> None:
    """Keeps what the ADR agent wrote. Each text was redacted and scanned, and nothing changes it from here."""
    conn.execute(
        "UPDATE chatroom.chat_draft SET state = 'written', answer = %s, made_by = %s "
        "WHERE owner = %s AND id = %s AND state = 'writing'",
        (Jsonb(answer), Jsonb(made_by), owner, draft_id),
    )


def fail(conn: Connection, owner: str, draft_id: str, problem: str) -> None:
    """Ends an ask that gave nothing. problem: what the owner reads."""
    conn.execute(
        "UPDATE chatroom.chat_draft SET state = 'failed', problem = %s "
        "WHERE owner = %s AND id = %s AND state = 'writing'",
        (problem, owner, draft_id),
    )


def end_cut_off(conn: Connection, owner: str) -> bool:
    """Ends each ask a restart cut off, so the owner can ask again. Whether there was any."""
    ended = conn.execute(
        "UPDATE chatroom.chat_draft SET state = 'failed', problem = %s "
        "WHERE owner = %s AND state = 'writing' AND started_at < now() - %s",
        (RESTARTED, owner, CUT_OFF),
    )
    return bool(ended.rowcount)


def get(conn: Connection, owner: str, draft_id: str, entry_id: str) -> dict[str, Any]:
    """A draft of this post, whatever became of it."""
    found = _rows(
        conn,
        "SELECT * FROM chatroom.chat_draft WHERE owner = %s AND id = %s AND entry_id = %s",
        owner,
        draft_id,
        entry_id,
    )
    return inbound.found(found[0] if found else None, "draft")


def to_save(conn: Connection, owner: str, draft_id: str, entry_id: str) -> dict[str, Any]:
    """The draft a save names. It must be this post's, written, and not saved yet."""
    draft = get(conn, owner, draft_id, entry_id)
    if draft["saved_as"]:
        raise errors.NotNow(SAVED)
    if not draft["answer"]:
        raise errors.NotNow(UNWRITTEN)
    return draft


def save(conn: Connection, owner: str, draft_id: str, saved_as: str, decision_id: str | None) -> None:
    """Links a draft to the decision it became: the post in the room, and the repo's decision when it has one."""
    conn.execute(
        "UPDATE chatroom.chat_draft SET saved_as = %s, decision_id = %s WHERE owner = %s AND id = %s",
        (saved_as, decision_id, owner, draft_id),
    )


def decision_of(conn: Connection, owner: str, entry_id: str) -> str | None:
    """The repo's decision this decision of the room was saved as, or None when it stayed in the room."""
    row = conn.execute(
        "SELECT decision_id FROM chatroom.chat_draft WHERE owner = %s AND saved_as = %s AND decision_id IS NOT NULL",
        (owner, entry_id),
    ).fetchone()
    return row[0] if row else None
