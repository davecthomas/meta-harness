"""Every connection says who is asking, and the database holds each user to their own rows
(AGENTS.md, row_rules.py).

`db.session(work)` and every connection a service's pool lends tell the database who the work reads as, and work as
the role the row rules apply to. `db.connect` says nobody and works as the tables' owner: only `db.py` calls it.
"""

import re
import uuid
from pathlib import Path

import pytest

from meta_harness import db, migrations, row_rules
from meta_harness.work import Work
import goal_rows

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"


def test_no_code_opens_a_connection_that_says_nobody() -> None:
    connecting = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.name != "db.py" and re.search(r"\bdb\.connect\b|psycopg\.connect\(|ConnectionPool\(", path.read_text())
    )
    assert not connecting, f"open the connection with db.session(work), or take it from db.pool: {connecting}"


def test_only_migrate_works_as_the_tables_owner() -> None:
    owning = sorted(str(path.relative_to(SRC)) for path in SRC.rglob("*.py") if "db.as_owner(" in path.read_text())
    assert owning == ["cli.py"], owning


def _said(conn) -> tuple[str, str, str]:
    row = conn.execute(
        "SELECT current_user, current_setting(%s, true), current_setting(%s, true)", db.ASKING[:2]
    ).fetchone()
    return (row[0], row[1] or "", row[2] or "")


def _role_and_repo(conn) -> tuple[str, str]:
    row = conn.execute("SELECT current_setting(%s, true), current_setting(%s, true)", db.ASKING[2:]).fetchone()
    return (row[0] or "", row[1] or "")


@pytest.fixture
def migrated(conn):
    migrations.apply(conn)


@pytest.mark.db
def test_a_session_says_who_is_asking_and_a_connection_given_back_forgets_it(migrated) -> None:
    with Work.from_request("ana@example.com", "user").run():
        with db.session(autocommit=True) as conn:
            assert _said(conn) == (db.APP_ROLE, "ana@example.com", "")
    with db.session(Work.from_request("root@example.com", "admin"), autocommit=True) as conn:
        assert _said(conn)[1:] == ("root@example.com", "1") and _reading(conn) == ""
    with db.session(Work.from_request("root@example.com", "admin", reading=True), autocommit=True) as conn:
        assert _reading(conn) == "1", "a request whose method changes nothing says it only reads"
    with db.connect(autocommit=True) as conn:
        assert _said(conn)[1:] == ("", ""), "a connection given back reads as nobody named"
        assert _reading(conn) == "", "and as no reader"
        assert _said(conn)[0] != db.APP_ROLE, "and works as the owner"


def _reading(conn) -> str:
    return conn.execute("SELECT current_setting(%s, true)", (db.READING,)).fetchone()[0] or ""


@pytest.mark.db
def test_a_session_says_the_role_beside_the_admin_flag_and_muxxys_own_repo(migrated, monkeypatch) -> None:
    """The role goes beside the admin flag, which code from before the role still reads, and the rules learn
    Muxxy's own repo from the session (row_rules.py)."""
    from meta_harness.planner import muxxy_devs

    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: "acme/muxxy")
    with db.session(Work.from_request("dev@example.com", "muxxy_dev"), autocommit=True) as conn:
        assert _said(conn)[1:] == ("dev@example.com", "")
        assert _role_and_repo(conn) == ("muxxy_dev", "acme/muxxy")
        assert conn.execute("SELECT planner.muxxy_role(), planner.muxxy_own_repo()").fetchone() == (
            "muxxy_dev",
            "acme/muxxy",
        )
    with db.session(Work.from_request("root@example.com", "admin"), autocommit=True) as conn:
        assert _role_and_repo(conn) == ("admin", "acme/muxxy")
    with db.session(Work.for_deployment("a test"), autocommit=True) as conn:
        assert _role_and_repo(conn) == ("", "acme/muxxy"), "work that names nobody has no role"
    with db.connect(autocommit=True) as conn:
        assert _role_and_repo(conn) == ("", ""), "a connection given back forgets them"
        # Code from before the role sets only the admin flag: the rules read its role from the flag.
        conn.execute("SELECT set_config('muxxy.admin', '1', false)")
        assert conn.execute("SELECT planner.muxxy_role()").fetchone() == ("admin",)
        conn.execute("SELECT set_config('muxxy.admin', '', false)")
        assert conn.execute("SELECT planner.muxxy_role()").fetchone() == ("user",)


@pytest.mark.db
def test_a_pooled_connection_says_who_is_asking_and_forgets_it_when_given_back(migrated) -> None:
    pool = db.pool(max_size=1)
    try:
        with Work.from_request("bo@example.com", "user").run():
            with pool.connection() as conn:
                assert _said(conn) == (db.APP_ROLE, "bo@example.com", "")
        with pool.getconn() as conn:
            assert _said(conn)[1:] == ("", "")
    finally:
        pool.close()


def _goal(conn, owner: str, audience: str | None = None) -> str:
    goal_id = "g-" + uuid.uuid4().hex[:12]
    goal_rows.insert(conn, owner, goal_id=goal_id, repos=["o/r"], label=f"mh:test-{goal_id}", audience=audience)
    return goal_id


def _task(conn, goal_id: str | None) -> str:
    task_id = "t-" + uuid.uuid4().hex[:12]
    conn.execute(
        "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, name, "
        "description, acceptance_checks, status) VALUES (%s, 'planner', %s, 'o/r', 'bug', %s, 0, 'Fix it', "
        "'fix-it', 'Do it.', '[]', 'queued')",
        (task_id, f"ref-{task_id}", goal_id),
    )
    return task_id


@pytest.mark.db
def test_a_user_reads_only_their_own_goals_and_what_was_made_for_them(conn, migrated) -> None:
    ana, bo = f"ana-{uuid.uuid4().hex[:6]}@example.com", f"bo-{uuid.uuid4().hex[:6]}@example.com"
    mine, theirs, system = _goal(conn, ana), _goal(conn, bo), _goal(conn, "system", "sysadmin")
    my_task, their_task, loose = _task(conn, mine), _task(conn, theirs), _task(conn, None)
    for task in (my_task, their_task):
        conn.execute(
            "INSERT INTO tasks.task_message (task_id, actor, body, deliver) VALUES (%s, 'planner', 'hi', 'next')",
            (task,),
        )
        conn.execute(
            "INSERT INTO tasks.health_impact (task_id, attempt, cause, revision) VALUES (%s, 0, 'TimeoutError', 1)",
            (task,),
        )
    ids = [mine, theirs, system]
    tasks = [my_task, their_task, loose]

    def seen(work: Work) -> tuple[set, set, set]:
        with db.session(work, autocommit=True) as held:
            goals = {r[0] for r in held.execute("SELECT id FROM planner.goal WHERE id = ANY(%s)", (ids,))}
            found = {r[0] for r in held.execute("SELECT id FROM tasks.task WHERE id = ANY(%s)", (tasks,))}
            said = {
                r[0] for r in held.execute("SELECT task_id FROM tasks.task_message WHERE task_id = ANY(%s)", (tasks,))
            }
            assert {
                r[0] for r in held.execute("SELECT task_id FROM tasks.health_impact WHERE task_id = ANY(%s)", (tasks,))
            } == said
        return goals, found, said

    assert seen(Work.from_request(ana, "user")) == ({mine}, {my_task}, {my_task})
    assert seen(Work.from_request(ana, "admin")) == ({mine, system}, {my_task, loose}, {my_task}), (
        "an admin also sees the sysadmin's goals and the deployment's own tasks, and no other user's"
    )
    assert seen(Work.for_deployment("a test")) == (set(ids), set(tasks), {my_task, their_task})


@pytest.mark.db
def test_a_sysadmin_reads_every_goal_and_its_tasks_only_while_their_work_reads_widely(conn, migrated) -> None:
    """A sysadmin reads every user's goal, and what was made for it, in a read about one goal or task or of the
    list of every goal (owners.may_read, inbound.reads_every_goal). A change and every other list read and write only
    the goals they may change, and a user reads as before."""
    root, ana = f"root-{uuid.uuid4().hex[:6]}@example.com", f"ana-{uuid.uuid4().hex[:6]}@example.com"
    mine, hers, system = _goal(conn, root), _goal(conn, ana), _goal(conn, "system", "sysadmin")
    my_task, her_task = _task(conn, mine), _task(conn, hers)
    conn.execute(
        "INSERT INTO tasks.task_message (task_id, actor, body, deliver) VALUES (%s, 'planner', 'hi', 'next')",
        (her_task,),
    )
    conn.execute(
        "INSERT INTO planner.talk_line (owner, conversation, ended, says) VALUES (%s, gen_random_uuid(), 'done', 'x')",
        (ana,),
    )
    ids, tasks = [mine, hers, system], [my_task, her_task]

    def seen(work: Work) -> tuple[set, set, set, int]:
        with db.session(work, autocommit=True) as held:
            goals = {r[0] for r in held.execute("SELECT id FROM planner.goal WHERE id = ANY(%s)", (ids,))}
            found = {r[0] for r in held.execute("SELECT id FROM tasks.task WHERE id = ANY(%s)", (tasks,))}
            said = {
                r[0] for r in held.execute("SELECT task_id FROM tasks.task_message WHERE task_id = ANY(%s)", (tasks,))
            }
            talk = held.execute("SELECT count(*) FROM planner.talk_line WHERE owner = %s", (ana,)).fetchone()[0]
        return goals, found, said, talk

    assert seen(Work.from_request(root, "admin", reading=True)) == (set(ids), set(tasks), {her_task}, 0), (
        "every goal, its tasks and what was said to them; never what belongs to one person alone"
    )
    assert seen(Work.from_request(root, "admin")) == ({mine, system}, {my_task}, set(), 0), (
        "a change, or any other list: as before"
    )
    assert seen(Work.from_request(ana, "user", reading=True)) == ({hers}, {her_task}, {her_task}, 1), (
        "a user reads only their own, as before"
    )
    # A service that reads for the sysadmin reads as widely only when the sysadmin's own request only read.
    passed = Work.from_request("planner", None, root, "1", reading=True, for_reading="1")
    assert seen(passed)[0] == set(ids)
    assert seen(Work.from_request("planner", None, root, "1", reading=True))[0] == {mine, system}

    # A change by the sysadmin finds no row of another user's goal, so it changes nothing.
    with db.session(Work.from_request(root, "admin"), autocommit=True) as held:
        changed = held.execute("UPDATE planner.goal SET statement = 'changed' WHERE id = %s", (hers,)).rowcount
        gone = held.execute("DELETE FROM tasks.task_message WHERE task_id = %s", (her_task,)).rowcount
    assert (changed, gone) == (0, 0)
    assert conn.execute("SELECT statement FROM planner.goal WHERE id = %s", (hers,)).fetchone()[0] != "changed"


@pytest.mark.db
def test_a_user_still_writes_what_they_may_not_read_back(conn, migrated) -> None:
    """The rules hold reads only: an insert in a user's request is theirs already."""
    other = _goal(conn, f"cy-{uuid.uuid4().hex[:6]}@example.com")
    with db.session(Work.from_request("ana@example.com", "user"), autocommit=True) as held:
        held.execute(
            "INSERT INTO planner.goal_update (goal_id, number, digest, headline, body) VALUES (%s, 1, 'd', 'h', 'b')",
            (other,),
        )
        assert not held.execute("SELECT 1 FROM planner.goal_update WHERE goal_id = %s", (other,)).fetchall()


def test_every_users_table_has_a_rule() -> None:
    tables = {*row_rules.RULES, *row_rules.BY_STORE}
    assert row_rules.GOAL in tables and row_rules.TASK in tables
    assert len(tables) == (
        len(row_rules.BY_GOAL)
        + len(row_rules.SPEND_BY_GOAL)
        + len(row_rules.BY_TASK)
        + len(row_rules.BY_OWNER)
        + len(row_rules.BY_STORE)
        + len(row_rules.BY_SYSADMIN)
        + len(row_rules.BY_SERVICE)
        + 2
    )


@pytest.mark.db
def test_a_step_as_another_work_reads_its_rows_and_is_part_of_the_callers_transaction(migrated) -> None:
    """One user's save looks at every user's rows for one step (db.step_as), then reads as that user again."""
    everyone = Work.for_deployment("a look at every user's goals")
    ana, bo = (f"{name}-{uuid.uuid4().hex[:6]}@example.com" for name in ("ana", "bo"))
    with db.connect(autocommit=True) as conn:
        hers = _goal(conn, ana)

    def seen(conn) -> int:
        return conn.execute("SELECT count(*) FROM planner.goal WHERE id = %s", (hers,)).fetchone()[0]

    with db.session(Work.from_request(bo, "user"), autocommit=True) as conn:
        assert seen(conn) == 0
        with pytest.raises(RuntimeError, match="the save failed"), conn.transaction():
            with db.step_as(conn, everyone):
                assert seen(conn) == 1 and _said(conn) == (db.APP_ROLE, "", "")
                conn.execute("UPDATE planner.goal SET statement = 'changed' WHERE id = %s", (hers,))
            assert seen(conn) == 0 and _said(conn) == (db.APP_ROLE, bo, "")
            raise RuntimeError("the save failed")
        # What the step changed went with the transaction, and a step that fails leaves the reader as it was.
        with pytest.raises(RuntimeError), conn.transaction():
            with pytest.raises(RuntimeError), db.step_as(conn, everyone):
                raise RuntimeError("the step failed")
            assert _said(conn) == (db.APP_ROLE, bo, "") and seen(conn) == 0
            raise RuntimeError
        with db.step_as(conn, everyone):
            assert seen(conn) == 1
        assert _said(conn) == (db.APP_ROLE, bo, "") and seen(conn) == 0
    with db.connect(autocommit=True) as conn:
        assert conn.execute("SELECT statement FROM planner.goal WHERE id = %s", (hers,)).fetchone()[0] != "changed"
