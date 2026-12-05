"""Postgres connections for the control-plane components.

Every component owns one schema. In the cloud each connects as its own Cloud SQL
role; locally they share one database and one user.
"""

import os
import threading
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool
from meta_harness import environment

DEFAULT_DATABASE_URL = "postgresql://mh:mh@127.0.0.1:5444/mh"


def database_url() -> str:
    """The database the control plane uses: MH_DATABASE_URL, or the local `make up` Postgres."""
    return environment.MH_DATABASE_URL() or DEFAULT_DATABASE_URL


# How many connections one process keeps for `connect`, for each of its two kinds (autocommit or not). A caller
# waits LENT_WAIT_SECONDS for one when all are lent, then is refused: a wait that long is a connection never
# given back.
LENT_MOST = 40
LENT_WAIT_SECONDS = 30.0


class Lent(psycopg.Connection):
    """A connection `connect` lends from the process's pool. Leaving its `with` block, or closing it, gives it
    back for the next caller, where a connection used to be opened and closed for every block: a service or a
    test run that opened thousands a minute ran the host out of ports, and new connections were then dropped."""

    lent = False

    def __exit__(self, *exc: Any) -> None:
        super().__exit__(*exc)
        self.close()

    def close(self) -> None:
        home = getattr(self, "_pool", None)
        if self.lent and home is not None and not home.closed:
            self.lent = False
            home.putconn(self)
        else:
            self.lent = False
            super().close()


_lenders: dict[tuple[int, str, bool], ConnectionPool] = {}
_making = threading.Lock()


def _lender(url: str, autocommit: bool) -> ConnectionPool:
    # A forked child has its own pools: a connection is never shared between processes.
    key = (os.getpid(), url, autocommit)
    found = _lenders.get(key)
    if found is None:
        with _making:
            found = _lenders.get(key)
            if found is None:

                def given_back(conn: psycopg.Connection) -> None:
                    """As a closed connection left things: no session lock held, and the kind it was lent as."""
                    conn.autocommit = True
                    conn.execute("SELECT pg_advisory_unlock_all()")
                    conn.autocommit = autocommit

                found = _lenders[key] = ConnectionPool(
                    url,
                    min_size=0,
                    max_size=LENT_MOST,
                    timeout=LENT_WAIT_SECONDS,
                    open=True,
                    connection_class=Lent,
                    reset=given_back,
                    # Never a prepared statement kept on the server: a migration may change a table under one.
                    kwargs={"autocommit": autocommit, "prepare_threshold": None},
                )
    return found


def connect(url: str | None = None, *, autocommit: bool = False) -> psycopg.Connection:
    """A connection, lent from the process's pool. Leaving its `with` block or closing it gives it back; a
    block that is not autocommit commits as it ends, and rolls back when it raises."""
    conn = _lender(url or database_url(), autocommit).getconn()
    conn.lent = True
    return conn


def pool(url: str | None = None, max_size: int = 10) -> ConnectionPool:
    """A service's connection pool. Connections autocommit, so every `conn.transaction()` is a real
    transaction that commits when its block ends, never a savepoint inside an implicit one."""
    return ConnectionPool(url or database_url(), min_size=1, max_size=max_size, open=True, kwargs={"autocommit": True})
