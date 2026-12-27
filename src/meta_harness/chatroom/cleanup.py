"""Preview and permanently remove whole discussions that only architects took part in."""

import json

from psycopg import Connection
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import db, errors
from meta_harness.chatroom import store


class Thread(BaseModel):
    """One selected thread at the last post the person saw in the preview."""

    model_config = ConfigDict(extra="forbid", strict=True)
    root_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    seen: int = Field(gt=0, le=2**63 - 1)


class Selection(BaseModel):
    """The confirmation names each thread separately, never a filter that could pick up new posts."""

    model_config = ConfigDict(extra="forbid", strict=True)
    threads: list[Thread] = Field(min_length=1, max_length=500)
    confirm: bool


def candidates(conn: Connection, owner: str, repo_id: str | None = None, roots: list[str] | None = None) -> list[dict]:
    """Threads the owner can remove. A citation from outside the thread protects its source, even across repo tabs."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """
            WITH protected AS (
                SELECT root_id FROM chatroom.chat_turn
                 WHERE owner = %(owner)s AND state IN ('queued', 'claimed')
                UNION ALL
                SELECT e.root_id FROM chatroom.chat_draft d
                  JOIN chatroom.chat_entry e ON e.owner = d.owner AND e.id = d.entry_id
                 WHERE d.owner = %(owner)s
                UNION ALL
                SELECT e.root_id FROM chatroom.chat_pair p
                  JOIN chatroom.chat_entry e ON e.owner = p.owner AND e.id IN (p.root_id, p.first_id, p.second_id)
                 WHERE p.owner = %(owner)s
                UNION ALL
                SELECT e.root_id FROM chatroom.chat_entry citing
                  CROSS JOIN LATERAL jsonb_array_elements_text(citing.source->'entries') AS cited(id)
                  JOIN chatroom.chat_entry e ON e.owner = citing.owner AND e.id = cited.id
                 WHERE citing.owner = %(owner)s AND citing.root_id <> e.root_id
            ), threads AS (
                SELECT root_id, max(seq) AS seen, count(*) AS posts
                  FROM chatroom.chat_entry
                 WHERE owner = %(owner)s AND (%(roots)s::text[] IS NULL OR root_id = ANY(%(roots)s))
                 GROUP BY root_id HAVING bool_and(seat IS NOT NULL)
            )
            SELECT t.root_id, root.repo_name, coalesce(root.subject, '') AS subject, root.text,
                   latest.at, t.seen, t.posts
              FROM threads t
              JOIN chatroom.chat_entry root ON root.owner = %(owner)s AND root.id = t.root_id
              JOIN chatroom.chat_entry latest ON latest.owner = root.owner AND latest.seq = t.seen
             WHERE (%(repo)s::text IS NULL OR root.repo_id = %(repo)s)
               AND NOT EXISTS (SELECT 1 FROM protected p WHERE p.root_id = t.root_id)
             ORDER BY t.seen DESC
            """,
            {"owner": owner, "repo": repo_id, "roots": roots},
        ).fetchall()


def delete(owner: str, selection: Selection) -> list[str]:
    """Recheck the entire selection under the room lock. A changed or protected thread cancels the whole batch."""
    chosen = {thread.root_id: thread.seen for thread in selection.threads}
    if not selection.confirm or len(chosen) != len(selection.threads):
        raise errors.YoursToFix("Select each thread once and confirm deletion.")
    roots = list(chosen)
    with db.session() as conn:
        store.lock(conn, owner)
        current = candidates(conn, owner, roots=roots)
        if {row["root_id"]: row["seen"] for row in current} != chosen:
            raise errors.NotNow(
                "A selected thread changed or can't be deleted. Nothing was deleted. Review the list again."
            )

        # Keep the source keys of completed run updates. Otherwise a replay would pay to discuss them again.
        conn.execute(
            "UPDATE chatroom.chat_turn SET root_id = NULL, entry_id = NULL, parent_id = NULL, source_ids = '[]' "
            "WHERE owner = %s AND root_id = ANY(%s) AND kind = 'note'",
            (owner, roots),
        )
        conn.execute("DELETE FROM chatroom.chat_turn WHERE owner = %s AND root_id = ANY(%s)", (owner, roots))
        conn.execute("SELECT set_config('chatroom.cleanup', %s, true)", (json.dumps(chosen),))
        conn.execute("DELETE FROM chatroom.chat_entry WHERE owner = %s AND root_id = ANY(%s)", (owner, roots))
        store.bump(conn, owner)
    return roots
