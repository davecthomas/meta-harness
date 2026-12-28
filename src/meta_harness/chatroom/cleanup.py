"""Preview whole discussions and remove exactly the set the owner confirmed."""

import json

from psycopg import Connection
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import db, errors
from meta_harness.chatroom import store
from meta_harness.planner import decisions


class Thread(BaseModel):
    """Require the preview's warnings too. An old console promised to keep the person's posts and drafts."""

    model_config = ConfigDict(extra="forbid", strict=True)
    root_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    seen: int = Field(gt=0, le=2**63 - 1)
    personal: bool
    decision: bool
    draft: str

    def matches(self, row: dict) -> bool:
        """The selected posts and drafts must still be the ones the person saw."""
        return all(row[key] == value for key, value in self.model_dump().items())


class Selection(BaseModel):
    """The confirmation names each thread separately, never a filter that could pick up new posts."""

    model_config = ConfigDict(extra="forbid", strict=True)
    threads: list[Thread] = Field(min_length=1)
    confirm: bool


def candidates(conn: Connection, owner: str, repo_id: str | None = None, roots: list[str] | None = None) -> list[dict]:
    """Every thread on this repo tab. A comparison belongs to both tabs, as it does in store.entries."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """
            WITH drafts AS (
                SELECT e.root_id, string_agg(d.id || d.state, ',' ORDER BY d.seq) AS stamp
                  FROM chatroom.chat_draft d
                  JOIN chatroom.chat_entry e ON e.owner = d.owner AND e.id = d.entry_id
                 WHERE d.owner = %(owner)s AND d.saved_as IS NULL AND d.state <> 'failed'
                 GROUP BY e.root_id
            ), posts AS (
                SELECT root_id, parent_id, repo_id, repo_name, subject, text, kind, alternative, why,
                       first_value(seq) OVER latest AS seen, first_value(at) OVER latest AS at,
                       count(*) OVER thread AS posts, bool_or(seat IS NULL) OVER thread AS personal,
                       bool_or(kind = 'decision') OVER thread AS decision
                  FROM chatroom.chat_entry
                 WHERE owner = %(owner)s AND (%(roots)s::text[] IS NULL OR root_id = ANY(%(roots)s))
                 WINDOW thread AS (PARTITION BY root_id), latest AS (thread ORDER BY seq DESC)
            )
            SELECT t.root_id, t.repo_name, coalesce(t.subject, '') AS subject, t.text,
                   t.kind, t.alternative, t.why, t.at, t.seen, t.posts, t.personal, t.decision,
                   pair.second_repo_name, coalesce(drafts.stamp, '') AS draft
              FROM posts t
              LEFT JOIN chatroom.chat_pair pair ON pair.owner = %(owner)s AND pair.root_id = t.root_id
              LEFT JOIN drafts ON drafts.root_id = t.root_id
             WHERE t.parent_id IS NULL
               AND (%(repo)s::text IS NULL OR t.repo_id = %(repo)s OR pair.second_repo_id = %(repo)s)
             ORDER BY t.seen
            """,
            {"owner": owner, "repo": repo_id, "roots": roots},
        ).fetchall()


def _check_links(conn: Connection, owner: str, roots: list[str]) -> None:
    """Only a thread the owner is keeping needs its sources to survive."""
    kept = conn.execute(
        """
        WITH sources AS (
            SELECT cited.id FROM chatroom.chat_entry citing
              CROSS JOIN LATERAL jsonb_array_elements_text(citing.source->'entries') AS cited(id)
             WHERE citing.owner = %(owner)s AND NOT (citing.root_id = ANY(%(roots)s))
            UNION ALL
            SELECT unnest(ARRAY[first_id, second_id]) FROM chatroom.chat_pair
             WHERE owner = %(owner)s AND NOT (root_id = ANY(%(roots)s))
        )
        SELECT 1 FROM sources s JOIN chatroom.chat_entry e ON e.id = s.id
         WHERE e.owner = %(owner)s AND e.root_id = ANY(%(roots)s) LIMIT 1
        """,
        {"owner": owner, "roots": roots},
    ).fetchone()
    if kept:
        raise errors.NotNow("Another thread uses a selected post. Select that thread too, or keep the post's thread.")


def delete(owner: str, selection: Selection) -> list[str]:
    """Recheck the entire selection under the room lock. One change cancels the whole batch."""
    chosen = {thread.root_id: thread for thread in selection.threads}
    if not selection.confirm or len(chosen) != len(selection.threads):
        raise errors.YoursToFix("Select each thread once and confirm deletion.")
    roots = list(chosen)
    with db.session() as conn:
        store.lock(conn, owner)
        current = candidates(conn, owner, roots=roots)
        if len(current) != len(chosen) or not all(chosen[row["root_id"]].matches(row) for row in current):
            raise errors.NotNow("A selected thread changed. Check the list and try again.")
        _check_links(conn, owner, roots)

        # Keep the source keys of completed run updates. Otherwise a replay would pay to discuss them again.
        conn.execute(
            "UPDATE chatroom.chat_turn SET root_id = NULL, entry_id = NULL, parent_id = NULL, source_ids = '[]' "
            "WHERE owner = %s AND root_id = ANY(%s) AND kind = 'note'",
            (owner, roots),
        )
        conn.execute("DELETE FROM chatroom.chat_turn WHERE owner = %s AND root_id = ANY(%s)", (owner, roots))
        conn.execute("DELETE FROM chatroom.chat_pair WHERE owner = %s AND root_id = ANY(%s)", (owner, roots))
        conn.execute(
            "DELETE FROM chatroom.chat_draft d USING chatroom.chat_entry e "
            "WHERE d.owner = %s AND e.owner = d.owner AND e.id = d.entry_id AND e.root_id = ANY(%s)",
            (owner, roots),
        )
        versions = {thread.root_id: thread.seen for thread in selection.threads}
        conn.execute("SELECT set_config('chatroom.confirmed_threads', %s, true)", (json.dumps(versions),))
        removed = conn.execute(
            "DELETE FROM chatroom.chat_entry WHERE owner = %s AND root_id = ANY(%s) RETURNING id", (owner, roots)
        )
        decisions.unlink_posts(conn, owner, [post for (post,) in removed])
        store.bump(conn, owner)
    return roots
