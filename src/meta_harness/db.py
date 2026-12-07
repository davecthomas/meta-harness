"""Postgres connections for the control-plane components.

Every component owns one schema. In the cloud each connects as its own Cloud SQL
role; locally they share one database and one user.
"""

import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool
from meta_harness import environment

DEFAULT_DATABASE_URL = "postgresql://mh:mh@127.0.0.1:5444/mh"


def database_url() -> str:
    """The database the control plane uses: MH_DATABASE_URL, or the local `make up` Postgres."""
    return environment.MH_DATABASE_URL() or DEFAULT_DATABASE_URL


# How many idle connections one process keeps for `connect`, for each of its two kinds (autocommit or not), and
# how long one may sit idle before it is closed, or checked before it is lent again.
KEPT_MOST = 20
KEPT_SECONDS = 300.0
TRUSTED_SECONDS = 30.0


class Lent(psycopg.Connection):
    """A connection `connect` lends. Leaving its `with` block, or closing it, gives it back for the next caller,
    where a connection used to be opened and closed for every block: a service or a test run that opened
    thousands a minute ran the host out of ports, and new connections were then dropped."""

    home: tuple[int, str, bool] | None = None
    idle_since = 0.0

    def close(self) -> None:
        """Gives the connection back. The end of a `with` block closes its connection, so it comes here too."""
        home, self.home = self.home, None
        if home is None or not _give_back(self, home):
            super().close()


_kept: dict[tuple[int, str, bool], list[Lent]] = {}
_keeping = threading.Lock()


def _give_back(conn: Lent, home: tuple[int, str, bool]) -> bool:
    """Keeps a connection for the next caller, as a closed one left things: no transaction open, no session lock
    held, the kind it was lent as. False when it is not kept: it is broken, or enough are kept already."""
    try:
        if conn.closed or conn.broken:
            return False
        if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            conn.rollback()
        conn.autocommit = True
        # Nor who the last caller read as: the next one says so itself, or reads as nobody named (session).
        conn.execute("SELECT pg_advisory_unlock_all(), set_config(%s, '', false), set_config(%s, '', false)", ASKING)
        conn.autocommit = home[2]
    except psycopg.Error:
        return False
    conn.idle_since = time.monotonic()
    with _keeping:
        kept = _kept.setdefault(home, [])
        if len(kept) >= KEPT_MOST:
            return False
        kept.append(conn)
    return True


def _usable(conn: Lent, now: float) -> bool:
    idle = now - conn.idle_since
    if conn.closed or conn.broken or idle > KEPT_SECONDS:
        return False
    if idle > TRUSTED_SECONDS:
        try:
            conn.execute("SELECT 1")
            if not conn.autocommit:
                conn.rollback()
        except psycopg.Error:
            return False
    return True


def connect(url: str | None = None, *, autocommit: bool = False) -> psycopg.Connection:
    """A connection: one given back earlier when there is one, else a new one, opened now, so a database that
    is not there is said at once. Leaving its `with` block or closing it gives it back; a block that is not
    autocommit commits as it ends, and rolls back when it raises."""
    # A forked child keeps its own: a connection is never shared between processes.
    home = (os.getpid(), url or database_url(), autocommit)
    now = time.monotonic()
    while True:
        with _keeping:
            kept = _kept.get(home)
            conn = kept.pop() if kept else None
        if conn is None:
            # Never a prepared statement kept on the server: a migration may change a table under one.
            conn = Lent.connect(home[1], autocommit=autocommit, prepare_threshold=None)
            break
        if _usable(conn, now):
            break
        psycopg.Connection.close(conn)
    conn.home = home
    return conn


# The session settings that say who a connection reads as: the user, and whether it reads everything (an admin's
# or the deployment's own work). The row policies of the users' tables read them
# (docs/specs/service-classes/05-database.md).
ASKING = ("muxxy.for_user", "muxxy.reads_all")


def _say(conn: psycopg.Connection, work: Any) -> None:
    """Tells the database who the connection reads as, outside any transaction so a rollback cannot undo it."""
    autocommit = conn.autocommit
    conn.autocommit = True
    conn.execute(
        "SELECT set_config(%s, %s, false), set_config(%s, %s, false)",
        (ASKING[0], work.for_user or "", ASKING[1], "1" if work.for_user is None or work.is_admin else ""),
    )
    conn.autocommit = autocommit


def _work(work: Any) -> Any:
    if work is not None:
        return work
    from meta_harness import work as works

    return works.current()


def session(work: Any = None, url: str | None = None, *, autocommit: bool = False) -> psycopg.Connection:
    """A connection that has told the database who is asking: the work's user, and whether the work reads
    everything, which the deployment's own work and an admin's do. The settings hold until the connection is
    given back, whatever a transaction on it does. work: a `Work` (meta_harness/work.py); none is the work in
    effect now."""
    conn = connect(url, autocommit=autocommit)
    try:
        _say(conn, _work(work))
    except BaseException:
        psycopg.Connection.close(conn)
        raise
    return conn


class Pool(ConnectionPool):
    """A service's connection pool, whose every connection says who is asking, as `session`'s does."""

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[psycopg.Connection]:
        with super().connection(timeout) as conn:
            _say(conn, _work(None))
            yield conn


def _forget(conn: psycopg.Connection) -> None:
    """A pooled connection given back reads as nobody named until its next caller says who they are."""
    conn.execute("SELECT set_config(%s, '', false), set_config(%s, '', false)", ASKING)


def pool(url: str | None = None, max_size: int = 10) -> Pool:
    """A service's connection pool. Connections autocommit, so every `conn.transaction()` is a real
    transaction that commits when its block ends, never a savepoint inside an implicit one."""
    return Pool(
        url or database_url(), min_size=1, max_size=max_size, open=True, kwargs={"autocommit": True}, reset=_forget
    )
