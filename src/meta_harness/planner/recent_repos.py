# Created by the meta-harness in run t-711506a0ed38:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The order every repo picker lists repos in: the ones the asker's own goals and tasks worked in, newest first,
then the rest in the order the list already had. It is worked out once, where the planner reads the repo list
(`GET /v1/repos`), so no picker sorts on its own."""

import psycopg

from meta_harness import db, owners
from meta_harness.tasks import store as task_store

_USED = f"""
SELECT lower(repo) AS repo, max(at) AS at FROM (
    SELECT unnest(repos) AS repo, updated_at AS at FROM planner.goal
    WHERE %(who)s::text IS NULL OR lower(COALESCE(owner, created_by)) = %(who)s
    UNION ALL
    SELECT repo, updated_at AS at FROM ({task_store.TASKS_TO_JOIN}) task
    WHERE %(who)s::text IS NULL OR lower(owner) = %(who)s
) used GROUP BY lower(repo) ORDER BY at DESC, repo
"""


def used_repos(conn: psycopg.Connection, who: str | None) -> list[str]:
    """The repos, in lower case, that this person's goals and tasks worked in, the most recently used first.
    who None reads everyone's, as a service's own work does."""
    with conn.cursor() as cur:
        cur.execute(_USED, {"who": who.lower() if who else None})
        return [row[0] for row in cur.fetchall()]


def recent_first(rows: list[dict], used: list[str]) -> list[dict]:
    """The rows (each with a `name`) with the used repos first, in the order of `used`; the rest keep their order."""
    rank = {name: place for place, name in enumerate(used)}
    return sorted(rows, key=lambda row: rank.get(row["name"].lower(), len(rank)))


def ordered(rows: list[dict]) -> list[dict]:
    """The rows put in the order for the person asking now."""
    if not rows:
        return rows
    with db.session() as conn:
        return recent_first(rows, used_repos(conn, owners.asking()))
