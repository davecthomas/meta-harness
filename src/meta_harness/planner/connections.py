"""The apps a person connected to Muxxy, such as Claude Code (docs/specs/connect-apps.md).

A connection is one row of `planner.app_connection`. The edge makes it when the person presses Allow and gives the
app a code. The app trades the code for tokens once, within a minute (`redeem`), and from then on the connection
stands until the person disconnects it, their access to Muxxy ends, or it goes 30 days unused. The edge asks
whether it stands on every request the app makes (`stands`).

Muxxy keeps no token. The edge signs and reads them, and gives this module only their SHA-256: the refresh token
that works now, and the one before it. A refresh token is replaced each time it is used (`rotate`). The one before
it still works for a minute and names the same successor, since an app may lose an answer or refresh twice at
once. Used later than that, it ends the connection: somebody else may hold it.

A person's apps make at most ten goals in 24 hours, counted over all their connections (`take_goal`): each goal may
start a paid planning run, and an app can repeat itself.
"""

from __future__ import annotations

import hmac
import uuid
from datetime import datetime
from typing import Any, LiteralString, NamedTuple, cast

import psycopg
from psycopg.rows import dict_row

from meta_harness import db
from meta_harness.work import Work

# How long a code can be traded after Allow, and how long the refresh token before the newest still works.
CODE_SECONDS = 60
REUSE_SECONDS = 60
# A connection no request has used for this long has ended.
UNUSED_DAYS = 30
# How many goals a person's apps may make in a day, and how often a use is written down.
GOALS_A_DAY = 10
USE_EVERY_SECONDS = 60
# A sysadmin ends another person's connections with their access, so that step reads as the deployment's own.
ENDS = Work.for_deployment("connections: end a person's apps with their access")

# A connection that stands: its code was traded, nobody ended it, and it was used in the last 30 days.
_STANDS = cast(
    LiteralString,
    "redeemed_at IS NOT NULL AND ended_at IS NULL "
    f"AND GREATEST(redeemed_at, last_used_at, rotated_at) > now() - interval '{UNUSED_DAYS} days'",
)
# Each of the times above as the condition a query asks. The numbers are this module's own, never a caller's.
_CODE_IN_TIME = cast(LiteralString, f"created_at > now() - interval '{CODE_SECONDS} seconds'")
_REUSED_IN_TIME = cast(LiteralString, f"rotated_at > now() - interval '{REUSE_SECONDS} seconds'")
_USE_IS_DUE = cast(
    LiteralString, f"last_used_at IS NULL OR last_used_at < now() - interval '{USE_EVERY_SECONDS} seconds'"
)


class Connected(NamedTuple):
    """Whose a connection is, and the name its app gave itself. first_use: this is the first time it was used."""

    owner: str
    app: str
    first_use: bool = False


def _same(one: str | None, other: str | None) -> bool:
    """Whether two hashes are the same, compared in constant time. None is no hash, and matches nothing."""
    return bool(one) and bool(other) and hmac.compare_digest(str(one), str(other))


def make(conn: psycopg.Connection, owner: str, app: str) -> str:
    """Makes a connection for the person who pressed Allow, and returns its id. It stands once its code is traded.

    app: the name the app gave itself."""
    connection = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO planner.app_connection (id, owner, app) VALUES (%s, %s, %s)",
        (connection, owner.strip().lower(), app),
    )
    return connection


def redeem(conn: psycopg.Connection, connection: str, client_hash: str, refresh_hash: str) -> Connected | None:
    """Trades a connection's code, once: whose it is, and the connection stands with this refresh token, which works
    for this client alone. None for a code older than a minute, an ended connection and one that does not exist. A
    second trade is None too, and ends the connection: one of the two who held the code was not the app."""
    with conn.transaction():
        row = conn.execute(
            f"SELECT redeemed_at IS NOT NULL, ended_at IS NOT NULL, {_CODE_IN_TIME}, owner, app "
            "FROM planner.app_connection WHERE id = %s FOR UPDATE",
            (connection,),
        ).fetchone()
        if row is None:
            return None
        redeemed, ended, fresh, owner, app = row
        if redeemed and not ended:
            conn.execute("UPDATE planner.app_connection SET ended_at = now() WHERE id = %s", (connection,))
        if redeemed or ended or not fresh:
            return None
        conn.execute(
            "UPDATE planner.app_connection SET redeemed_at = now(), client_hash = %s, refresh_hash = %s WHERE id = %s",
            (client_hash, refresh_hash, connection),
        )
        return Connected(str(owner), str(app))


def rotate(conn: psycopg.Connection, connection: str, client_hash: str, old_hash: str, new_hash: str) -> str | None:
    """Replaces a connection's refresh token with its successor, and returns the connection's owner, or None when
    the old token is refused.

    The token that works now is replaced. The one before it, sent again within a minute, is answered the same way
    and changes nothing, when it names the same successor. Sent later than that, it ends the connection. A token
    that is neither, or that another client sends, is refused and ends nothing, so nobody ends a connection by
    guessing."""
    with conn.transaction():
        row = conn.execute(
            f"SELECT owner, refresh_hash, previous_hash, client_hash, {_STANDS}, {_REUSED_IN_TIME} "
            "FROM planner.app_connection WHERE id = %s FOR UPDATE",
            (connection,),
        ).fetchone()
        if row is None:
            return None
        owner, current, previous, client, standing, recent = row
        if not standing or not _same(client_hash, client):
            return None
        if _same(old_hash, current):
            conn.execute(
                "UPDATE planner.app_connection SET previous_hash = refresh_hash, refresh_hash = %s, "
                "rotated_at = now() WHERE id = %s",
                (new_hash, connection),
            )
            return str(owner)
        if not _same(old_hash, previous):
            return None
        if recent:
            return str(owner) if _same(new_hash, current) else None
        conn.execute("UPDATE planner.app_connection SET ended_at = now() WHERE id = %s", (connection,))
        return None


def stands(conn: psycopg.Connection, connection: str) -> Connected | None:
    """Whose a connection that stands is, or None. It writes down that the connection was used, at most once a
    minute, which is what keeps one in use from ending."""
    row = conn.execute(
        f"SELECT owner, app, {_USE_IS_DUE}, last_used_at IS NULL FROM planner.app_connection "
        f"WHERE id = %s AND {_STANDS}",
        (connection,),
    ).fetchone()
    if row is None:
        return None
    if row[2]:
        conn.execute("UPDATE planner.app_connection SET last_used_at = now() WHERE id = %s", (connection,))
    return Connected(str(row[0]), str(row[1]), first_use=row[3])


def take_goal(conn: psycopg.Connection, connection: str) -> datetime | None:
    """Takes a place among the ten goals the connection's owner may make from their apps in 24 hours, counted over
    all their connections, ended ones too, and returns when it was taken, which names it. None when none is left, and for a connection that does not stand. Two
    requests at once wait for each other, so both cannot take the tenth."""
    with conn.transaction():
        row = conn.execute(
            f"SELECT lower(owner) FROM planner.app_connection WHERE id = %s AND {_STANDS}", (connection,)
        ).fetchone()
        if row is None:
            return None
        owner = row[0]
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"app-connection-goals:{owner}",))
        made = conn.execute(
            "SELECT count(*) FROM planner.app_connection c, unnest(c.goals_made) AS made "
            "WHERE lower(c.owner) = %s AND made > now() - interval '24 hours'",
            (owner,),
        ).fetchone()
        if made is not None and made[0] >= GOALS_A_DAY:
            return None
        taken = conn.execute(
            "UPDATE planner.app_connection SET goals_made = array_append(ARRAY(SELECT made FROM unnest(goals_made) "
            "AS made WHERE made > now() - interval '24 hours'), clock_timestamp()) WHERE id = %s "
            "RETURNING goals_made[cardinality(goals_made)]",
            (connection,),
        ).fetchone()
        return taken[0] if taken else None


def give_back_goal(conn: psycopg.Connection, connection: str, place: datetime) -> None:
    """Gives back the place `take_goal` returned, for a goal the planner refused to make. Asked twice, as a retry may,
    it gives back that place alone."""
    conn.execute(
        "UPDATE planner.app_connection SET goals_made = array_remove(goals_made, %s) WHERE id = %s",
        (place, connection),
    )


def of(conn: psycopg.Connection, owner: str) -> list[dict[str, Any]]:
    """The person's connections that stand, newest first: `id`, `app`, `created_at` and `last_used_at`."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT id, app, created_at, last_used_at FROM planner.app_connection "
            f"WHERE lower(owner) = %s AND {_STANDS} ORDER BY created_at DESC, id",
            (owner.strip().lower(),),
        ).fetchall()


def end(conn: psycopg.Connection, owner: str, connection: str) -> str | None:
    """Ends one of the person's connections, at once, and returns its app's name. None when it is not theirs, does not exist or ended
    before."""
    ended = conn.execute(
        "UPDATE planner.app_connection SET ended_at = now() WHERE id = %s AND lower(owner) = %s "
        "AND ended_at IS NULL RETURNING app",
        (connection, owner.strip().lower()),
    ).fetchone()
    return str(ended[0]) if ended else None


def end_all(conn: psycopg.Connection, owner: str) -> None:
    """Ends every connection of a person whose access to Muxxy ended, so that inviting them again brings none
    back. Part of the caller's transaction."""
    with db.step_as(conn, ENDS):
        conn.execute(
            "UPDATE planner.app_connection SET ended_at = now() WHERE lower(owner) = %s AND ended_at IS NULL",
            (owner.strip().lower(),),
        )
