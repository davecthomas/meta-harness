"""Postgres connections for the control-plane components.

Every component owns one schema. In the cloud each connects as its own Cloud SQL
role; locally they share one database and one user.
"""

import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any, cast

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
        conn.execute(FORGET)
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


# The session settings that say who a connection reads as: the user ("" for work that names nobody, which reads
# everything), and whether they are an admin. The row rules of the users' tables read them (row_rules.py).
ASKING = ("muxxy.for_user", "muxxy.admin")
# Whether the connection's work reads widely ("1", inbound.reads_every_goal): a sysadmin's such work reads every
# goal (owners.may_see). A change, and any other list, is held to the goals its user may change.
READING = "muxxy.reading"
# The role a connection works as, so the row rules hold: the owner of the tables, who migrates them, is a superuser
# in production, and Postgres applies no row rule to one. Until `mh migrate` has made it, a connection works as
# the owner.
APP_ROLE = "muxxy_app"
SAY = (
    "SELECT set_config('role', CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %s) THEN %s ELSE 'none' END,"
    " false), set_config(%s, %s, false), set_config(%s, %s, false), set_config(%s, %s, false)"
)
FORGET = (
    "SELECT pg_advisory_unlock_all(), set_config('role', 'none', false), set_config('muxxy.for_user', '', false),"
    " set_config('muxxy.admin', '', false), set_config('muxxy.reading', '', false)"
)


def _settings(work: Any) -> tuple[str, str, str]:
    """What the session settings say for this work: its user, whether they are an admin, and whether it only
    reads. Work that names nobody says none of them."""
    user = (work.for_user or "").strip().lower()
    return user, "1" if user and work.is_admin else "", "1" if user and work.reading else ""


def _say(conn: psycopg.Connection, work: Any) -> None:
    """Tells the database who the connection reads as, outside any transaction so a rollback cannot undo it."""
    autocommit = conn.autocommit
    conn.autocommit = True
    user, admin, reading = _settings(work)
    conn.execute(SAY, (APP_ROLE, APP_ROLE, ASKING[0], user, ASKING[1], admin, READING, reading))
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


@contextmanager
def step_as(conn: psycopg.Connection, work: Any) -> Iterator[None]:
    """One step of the caller's transaction, read as another work: the deployment's look at every user's rows in
    the middle of one user's save. A second `session` reads as another work too, but it sees nothing the
    transaction wrote, and what it changes stays when the transaction fails. This step is part of the transaction
    and is undone with it. After it the connection reads as it did before, whether or not the step failed, and
    throughout it works as the role the row rules hold. work: a `Work`."""
    names = (*ASKING, READING)
    read_as = (
        "SELECT COALESCE(current_setting(%s, true), ''), COALESCE(current_setting(%s, true), ''), "
        "COALESCE(current_setting(%s, true), '')"
    )
    # A setting made in a transaction goes when the transaction, or the step's savepoint, is rolled back.
    say = "SELECT set_config(%s, %s, true), set_config(%s, %s, true), set_config(%s, %s, true)"
    with conn.transaction():
        before = cast("tuple[str, str, str]", conn.execute(read_as, names).fetchone())
        conn.execute(say, [part for pair in zip(names, _settings(work), strict=True) for part in pair])
        yield
        conn.execute(say, [part for pair in zip(names, before, strict=True) for part in pair])


def now(conn: psycopg.Connection) -> datetime:
    """The database's time, which dates every column whose default is `now()`; inside a transaction, when it
    began. A time the code compares with one of those comes from here: the host's clock can run tens of
    milliseconds off the database's, and that flips the order of two close times."""
    # SELECT now() always answers one row.
    return cast("tuple[datetime]", conn.execute("SELECT now()").fetchone())[0]


def as_owner(url: str | None = None) -> psycopg.Connection:
    """A connection that works as the tables' owner, past every row rule: for `mh migrate`, which makes and
    changes the tables, and nothing else."""
    return connect(url, autocommit=True)


class Pool(ConnectionPool):
    """A service's connection pool, whose every connection says who is asking, as `session`'s does."""

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[psycopg.Connection]:
        with super().connection(timeout) as conn:
            _say(conn, _work(None))
            yield conn


def _forget(conn: psycopg.Connection) -> None:
    """A pooled connection given back works as the owner, for nobody named, until its next caller says who."""
    conn.execute(FORGET)


def pool(url: str | None = None, max_size: int = 10) -> Pool:
    """A service's connection pool. Connections autocommit, so every `conn.transaction()` is a real
    transaction that commits when its block ends, never a savepoint inside an implicit one."""
    return Pool(
        url or database_url(), min_size=1, max_size=max_size, open=True, kwargs={"autocommit": True}, reset=_forget
    )
