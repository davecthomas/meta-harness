"""The record of each pull request end a sweep recorded, kept by the pull request with its task beside it, and the
issue opened again whose next close has its follow-ups looked at. In Postgres."""

import shutil
import uuid
from datetime import UTC, datetime

import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from meta_harness import db, migrations
from meta_harness.events import store as event_store
from meta_harness.planner import store

pytestmark = pytest.mark.db
MIGRATION = migrations.PACKAGE_DIR / "planner" / "migrations" / "0104_ended_pull_request.sql"


@pytest.fixture
def conn():
    """The database, migrated; the test skips without Postgres."""
    try:
        with db.connect() as migrating:
            migrations.apply(migrating)
            event_store.sync_registry(migrating)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")
    with db.connect(autocommit=True) as conn:
        yield conn


def _url(number: int) -> str:
    return f"https://github.com/o/r/pull/{number}"


def test_each_pull_request_of_a_task_has_its_own_recorded_end(conn):
    """A task reopened after its pull request merged, or started over after a person closed it, opens a second one.
    The first one's end does not stand for it, and its own is recorded once."""
    task = f"t-{uuid.uuid4().hex[:12]}"
    try:
        store.save_pull_request_end(conn, task, _url(1), "closed")
        assert store.ended_pull_requests(conn, {task: _url(1)}) == {task}
        assert store.ended_pull_requests(conn, {task: _url(2)}) == set(), "the new one is open until it ends"

        store.save_pull_request_end(conn, task, _url(2), "merged")
        store.save_pull_request_end(conn, task, _url(2), "merged")

        assert store.ended_pull_requests(conn, {task: _url(2)}) == {task}
        rows = conn.execute(
            "SELECT pr_url, outcome FROM planner.ended_pull_request WHERE task_id = %s ORDER BY pr_url", (task,)
        ).fetchall()
        assert rows == [(_url(1), "closed"), (_url(2), "merged")]
        assert store.pull_request_ends(conn, {task: _url(2)}) == {task: "merged"}
        assert store.pull_request_ends(conn, {task: _url(1)}) == {task: "closed"}
        # Only a merge counts as merged: a failed task whose pull request merged closes (planner/sweep.py).
        assert store.merged_pull_requests(conn, {task: _url(2)}) == {task}
        assert store.merged_pull_requests(conn, {task: _url(1)}) == set()
    finally:
        conn.execute("DELETE FROM planner.ended_pull_request WHERE task_id = %s", (task,))


def test_an_end_kept_by_task_counts_only_for_a_task_with_none_kept_by_pull_request(conn):
    """An end recorded before ends were kept by pull request names none. It stands, as it did, for a task with no end
    kept by pull request, and a task that has one is judged by those alone."""
    old, both = (f"t-{uuid.uuid4().hex[:12]}" for _ in range(2))
    try:
        for task in (old, both):
            conn.execute("INSERT INTO planner.pull_request_end (task_id, outcome) VALUES (%s, 'merged')", (task,))
        store.save_pull_request_end(conn, both, _url(1), "merged")

        assert store.ended_pull_requests(conn, {old: _url(7), both: _url(2)}) == {old}
        assert store.ended_pull_requests(conn, {both: _url(1)}) == {both}
        assert store.pull_request_ends(conn, {old: _url(7)}) == {old: "merged"}
    finally:
        conn.execute("DELETE FROM planner.pull_request_end WHERE task_id = ANY(%s)", ([old, both],))
        conn.execute("DELETE FROM planner.ended_pull_request WHERE task_id = ANY(%s)", ([old, both],))


def test_an_issue_opened_again_has_its_next_close_looked_at_for_follow_ups_merged_from_then_on(conn, real_plans):
    goal = store.create(conn, "ana", store.NewGoal(statement="Work.", repos=["o/r"], label=f"mh:{uuid.uuid4().hex}"))
    looked, unlooked = (f"github:o/r#{uuid.uuid4().int % 10**9}" for _ in range(2))
    for ref, filed in ((looked, "github:o/r#900"), (unlooked, None)):
        conn.execute(
            "INSERT INTO planner.issue_link (ref, goal_id, repo, state, task_id, follow_ups_ref) "
            "VALUES (%s, %s, 'o/r', 'closed', 't-1', %s)",
            (ref, goal["id"], filed),
        )
    # From the database's clock, which dates follow_ups_since: the host's clock may be off it.
    (before,) = conn.execute("SELECT now()").fetchone()

    assert store.reopen_link(conn, goal["id"], looked) and store.reopen_link(conn, goal["id"], unlooked)

    rows = dict(
        (row[0], row[1:])
        for row in conn.execute(
            "SELECT ref, follow_ups_ref, follow_ups_since FROM planner.issue_link WHERE ref = ANY(%s)",
            ([looked, unlooked],),
        ).fetchall()
    )
    assert rows[looked][0] is None and rows[looked][1] >= before, "its earlier pull requests were looked at"
    assert rows[unlooked] == (None, None), "never looked at: every pull request it merged still is"


def _event(conn, event_type: str, task_id: str, pr_url: str) -> None:
    conn.execute(
        "INSERT INTO events.event (event_id, event_type, schema_version, time_utc, source, task_id, payload) "
        "VALUES (%s, %s, 1, %s, 'planner', %s, %s)",
        (uuid.uuid4(), event_type, datetime.now(UTC), task_id, Jsonb({"pr_url": pr_url})),
    )


def test_the_migration_keeps_by_pull_request_each_end_kept_by_task_whose_events_name_it(conn, tmp_path):
    """A task reopened before the migration has its earlier pull request's end kept by that pull request, so its
    new one is read until its own ends. A task whose events name no end keeps its end by task alone."""
    component = f"mhtest_{uuid.uuid4().hex[:8]}"
    schema = sql.Identifier(component)
    run = uuid.uuid4().hex[:8]
    reopened, merged, unnamed = f"t-{run}-1", f"t-{run}-2", f"t-{run}-3"
    try:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        conn.execute(
            sql.SQL(
                "CREATE TABLE {}.pull_request_end (task_id text PRIMARY KEY, outcome text NOT NULL, "
                "recorded_at timestamptz NOT NULL DEFAULT now())"
            ).format(schema)
        )
        conn.execute(sql.SQL("CREATE TABLE {}.issue_link (ref text PRIMARY KEY)").format(schema))
        for task, outcome in ((reopened, "closed"), (merged, "merged"), (unnamed, "merged")):
            conn.execute(
                sql.SQL("INSERT INTO {}.pull_request_end (task_id, outcome) VALUES (%s, %s)").format(schema),
                (task, outcome),
            )
        _event(conn, "pull_request_closed", reopened, _url(1))
        _event(conn, "pull_request_merged", reopened, _url(2))
        _event(conn, "pull_request_merged", merged, _url(3))
        directory = tmp_path / component / "migrations"
        directory.mkdir(parents=True)
        shutil.copy(MIGRATION, directory / MIGRATION.name)

        applied = migrations.apply(conn, tmp_path)

        assert [m.name for m in applied] == [MIGRATION.name]
        rows = conn.execute(
            sql.SQL("SELECT task_id, pr_url, outcome FROM {}.ended_pull_request ORDER BY task_id, pr_url").format(
                schema
            )
        ).fetchall()
        assert rows == [(reopened, _url(1), "closed"), (reopened, _url(2), "merged"), (merged, _url(3), "merged")]
        columns = conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = 'issue_link'",
            (component,),
        ).fetchall()
        assert ("follow_ups_since",) in columns
    finally:
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(schema))
        conn.execute("DELETE FROM events.event WHERE task_id = ANY(%s)", ([reopened, merged, unnamed],))
