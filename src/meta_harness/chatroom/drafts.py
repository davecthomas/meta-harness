"""What the ADR agent wrote for a post, and what it is writing now (chatroom/decisions.py).

An ask is one row, the owner's or Muxxy's own. It is `writing` from the ask, then `written` with the answer, or
`failed` with the reason. The caller owns the transaction and holds the room's lock (store.lock) for each change.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, LiteralString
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
# How the request_id of an ask Muxxy makes by itself starts.
AUTO: LiteralString = "auto:"
# The threads Muxxy asks the ADR agent about by itself, with how many times it has asked. An architect opened each one
# in the last day, since its owner turned agents on. No architect still has to reply in it, and it has no decision and
# no draft. An ask that failed gets one more try.
DUE: LiteralString = f"""
    SELECT * FROM (
        SELECT first.owner, first.id, first.seq, first.repo_id, (
                   SELECT count(*) FROM chatroom.chat_draft asked
                    WHERE asked.owner = first.owner AND asked.entry_id = first.id
                      AND starts_with(asked.request_id, '{AUTO}')
               ) AS tries
          FROM chatroom.chat_entry first JOIN chatroom.chat_room room ON room.owner = first.owner
         WHERE room.enabled AND first.at >= greatest(room.enabled_at, now() - interval '24 hours')
           AND first.parent_id IS NULL AND first.seat IS NOT NULL AND first.kind IN ('insight', 'proposal')
           AND NOT EXISTS (SELECT 1 FROM chatroom.chat_pair pair
                            WHERE pair.owner = first.owner AND pair.root_id = first.id)
           AND NOT EXISTS (SELECT 1 FROM chatroom.chat_turn turn
                            WHERE turn.owner = first.owner AND turn.root_id = first.id
                              AND turn.state IN ('queued', 'claimed'))
           AND NOT EXISTS (SELECT 1 FROM chatroom.chat_entry post
                             LEFT JOIN chatroom.chat_draft draft ON draft.owner = post.owner
                                  AND draft.entry_id = post.id AND draft.state IN ('writing', 'written')
                            WHERE post.owner = first.owner AND post.root_id = first.id
                              AND (post.kind = 'decision' OR draft.id IS NOT NULL))
    ) threads WHERE tries < 2
"""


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


def forms(conn: Connection, owner: str, entry_ids: list[str]) -> dict[str, Form]:
    """The form of each of these posts: the asks for a decision on it since the last one it was saved as."""
    asks: dict[str, list[dict[str, Any]]] = {entry_id: [] for entry_id in entry_ids}
    for ask in _rows(
        conn,
        "SELECT * FROM (SELECT *, max(seq) FILTER (WHERE saved_as IS NOT NULL) OVER (PARTITION BY entry_id) AS saved "
        "FROM chatroom.chat_draft WHERE owner = %s AND entry_id = ANY(%s)) asks "
        "WHERE seq > coalesce(saved, 0) ORDER BY seq DESC",
        owner,
        entry_ids,
    ):
        asks[ask["entry_id"]].append(ask)
    return {
        entry_id: Form(
            draft=next((ask for ask in found if ask["state"] == "written"), None),
            writing=found[0]["state"] == "writing",
            failed=found[0]["problem"] or None,
        )
        if found
        else Form()
        for entry_id, found in asks.items()
    }


def form(conn: Connection, owner: str, entry_id: str) -> Form:
    """The form of one post."""
    return forms(conn, owner, [entry_id])[entry_id]


def due(conn: Connection, owner: str) -> list[dict[str, Any]]:
    """This owner's rows of DUE, oldest thread first. `id` is the thread's first post."""
    return _rows(conn, f"{DUE} AND owner = %s ORDER BY seq", owner)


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
