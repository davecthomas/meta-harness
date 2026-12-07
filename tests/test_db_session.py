"""Every connection says who is asking (docs/specs/service-classes/05-database.md).

`db.session(work)` opens a connection and tells the database who the work reads as, and so does every connection a
service's pool lends, so the row policies of the users' tables can hold a user to their own goals whatever the
query says. `db.connect` says nobody: only `db.py` calls it.
"""

import re
from pathlib import Path

import pytest

from meta_harness import db
from meta_harness.work import Work

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"


def test_no_code_opens_a_connection_that_says_nobody() -> None:
    connecting = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.name != "db.py" and re.search(r"\bdb\.connect\b|psycopg\.connect\(|ConnectionPool\(", path.read_text())
    )
    assert not connecting, f"open the connection with db.session(work), or take it from db.pool: {connecting}"


def _asking(conn) -> tuple[str, str]:
    row = conn.execute("SELECT current_setting(%s, true), current_setting(%s, true)", db.ASKING).fetchone()
    return (row[0] or "", row[1] or "")


@pytest.mark.db
def test_a_session_says_who_is_asking_and_a_connection_given_back_forgets_it() -> None:
    with Work.from_request("ana@example.com", "user").run():
        with db.session(autocommit=True) as conn:
            assert _asking(conn) == ("ana@example.com", "")
    with db.session(Work.for_deployment("a test"), autocommit=True) as conn:
        assert _asking(conn) == ("", "1"), "the deployment's own work reads everything"
    with db.connect(autocommit=True) as conn:
        assert _asking(conn) == ("", ""), "a connection given back reads as nobody named"


@pytest.mark.db
def test_a_pooled_connection_says_who_is_asking_and_forgets_it_when_given_back() -> None:
    pool = db.pool(max_size=1)
    try:
        with Work.from_request("bo@example.com", "user").run():
            with pool.connection() as conn:
                assert _asking(conn) == ("bo@example.com", "")
        with pool.getconn() as conn:
            assert _asking(conn) == ("", ""), "a connection given back reads as nobody named"
    finally:
        pool.close()
