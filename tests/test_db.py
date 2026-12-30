"""db.connect reuses the connections given back to it, each as a closed one left things, and opens a new one at
once when none is idle."""

import pytest

from meta_harness import db

pytestmark = pytest.mark.db


def test_a_block_gives_its_connection_back_for_the_next_one(conn):
    seen = set()
    for _ in range(50):
        with db.connect(autocommit=True) as lent:
            seen.add(lent.execute("SELECT pg_backend_pid()").fetchone()[0])
    # Fifty blocks used to open fifty connections; enough of those in a minute ran the host out of ports.
    assert len(seen) < 10


def test_a_block_commits_as_it_ends_and_rolls_back_when_it_raises(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS public.lent_check (n integer)")
    conn.execute("TRUNCATE public.lent_check")
    try:
        with db.connect() as lent:
            lent.execute("INSERT INTO public.lent_check VALUES (1)")
        with pytest.raises(RuntimeError), db.connect() as lent:
            lent.execute("INSERT INTO public.lent_check VALUES (2)")
            raise RuntimeError
        assert conn.execute("SELECT array_agg(n) FROM public.lent_check").fetchone()[0] == [1]
    finally:
        conn.execute("DROP TABLE public.lent_check")


def test_a_closed_connection_holds_no_session_lock_for_the_next_caller(conn):
    held = db.connect(autocommit=True)
    held.execute("SELECT pg_advisory_lock(918273)")
    held.close()
    # Giving a connection back is finished behind the caller, so the lock is looked for until it is gone.
    for _ in range(200):
        left = conn.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = 918273").fetchone()
        if left[0] == 0:
            break
        conn.execute("SELECT pg_sleep(0.01)")
    assert left[0] == 0


def test_work_that_only_reads_can_write_through_no_connection_and_leaves_none_behind(conn):
    import psycopg

    with db.reads_only(statement_seconds=0.2):
        with db.session(autocommit=True) as first, db.session() as second:
            for held in (first, second):
                assert held.execute("SELECT 1").fetchone() == (1,)
                with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                    held.execute("CREATE TABLE public.never_made (n integer)")
        with db.connect(autocommit=True) as again, pytest.raises(psycopg.errors.QueryCanceled):
            again.execute("SELECT pg_sleep(5)")
    with db.connect(autocommit=True) as after:
        assert after.execute("SHOW default_transaction_read_only").fetchone() == ("off",)
        assert after.execute("SHOW statement_timeout").fetchone() == ("0",)


def test_a_database_that_is_not_there_is_said_at_once():
    import time

    import psycopg

    started = time.monotonic()
    with pytest.raises(psycopg.OperationalError):
        db.connect("postgresql://mh:mh@127.0.0.1:1/none")
    assert time.monotonic() - started < 5


def _asking(conn) -> tuple[str, str]:
    return conn.execute("SELECT current_setting(%s, true), current_setting(%s, true)", db.ASKING[:2]).fetchone()


def test_a_session_tells_the_database_who_is_asking_and_the_next_caller_starts_with_nobody(conn):
    from meta_harness.work import Work

    user = Work.from_request("ana@example.com", "user")
    with db.session(user) as held:
        assert _asking(held) == ("ana@example.com", "")
        # A rollback on the connection leaves who is asking as it was said.
        held.rollback()
        assert _asking(held) == ("ana@example.com", "")
    # The same connection, given back and lent again, reads as nobody named.
    with db.connect() as again:
        assert _asking(again) in (("", ""), (None, None))
    # The deployment's own work names nobody, and reads everything; an admin is said as one.
    with db.session(Work.for_deployment("a test")) as own:
        assert _asking(own) == ("", "")
    with db.session(Work.from_request("root@example.com", "admin")) as admin:
        assert _asking(admin) == ("root@example.com", "1")
