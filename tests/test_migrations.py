import uuid

import pytest
from psycopg import sql

from meta_harness import migrations


def _component(tmp_path, files: dict[str, str]):
    """A package dir holding one component with these migration files. Returns (package_dir, component)."""
    component = f"mhtest_{uuid.uuid4().hex[:8]}"
    directory = tmp_path / component / "migrations"
    directory.mkdir(parents=True)
    for name, body in files.items():
        (directory / name).write_text(body)
    return tmp_path, component


def test_discover_orders_by_file_name(tmp_path):
    package, component = _component(tmp_path, {"0002_b.sql": "", "0001_a.sql": ""})
    found = migrations.discover(package)
    assert [m.name for m in found[component]] == ["0001_a.sql", "0002_b.sql"]


def test_discover_refuses_a_misnamed_file(tmp_path):
    package, _ = _component(tmp_path, {"1_a.sql": ""})
    with pytest.raises(ValueError, match="NNNN_"):
        migrations.discover(package)


def test_discover_refuses_a_repeated_version(tmp_path):
    package, _ = _component(tmp_path, {"0001_a.sql": "", "0001_b.sql": ""})
    with pytest.raises(ValueError, match="share a version"):
        migrations.discover(package)


def test_the_shipped_migrations_are_well_formed():
    migrations.discover()


@pytest.mark.db
def test_apply_runs_each_migration_once_in_its_own_schema(conn, tmp_path):
    package, component = _component(
        tmp_path,
        {
            "0001_create.sql": "CREATE TABLE thing (id integer PRIMARY KEY);",
            "0002_insert.sql": "INSERT INTO thing VALUES (1);",
        },
    )
    try:
        first = migrations.apply(conn, package)
        second = migrations.apply(conn, package)
        assert [m.name for m in first] == ["0001_create.sql", "0002_insert.sql"]
        assert second == []
        rows = conn.execute(sql.SQL("SELECT id FROM {}.thing").format(sql.Identifier(component))).fetchall()
        assert rows == [(1,)]
    finally:
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(component)))


@pytest.mark.db
def test_a_failed_migration_leaves_nothing_behind(conn, tmp_path):
    package, component = _component(tmp_path, {"0001_bad.sql": "CREATE TABLE ok (id integer); SELECT nope;"})
    try:
        with pytest.raises(Exception):
            migrations.apply(conn, package)
        recorded = conn.execute(
            sql.SQL("SELECT count(*) FROM {}.schema_migrations").format(sql.Identifier(component))
        ).fetchone()
        assert recorded == (0,)
        exists = conn.execute("SELECT to_regclass(%s)", (f"{component}.ok",)).fetchone()
        assert exists == (None,)
    finally:
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(component)))


@pytest.mark.db
def test_a_migration_a_running_service_holds_a_lock_against_waits_briefly_and_tries_again(conn, monkeypatch):
    """A deploy migrates beside the running services: a lock they hold never stalls the queries behind it long."""
    from meta_harness import db

    schema = f"mhtest_{uuid.uuid4().hex[:8]}"
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    conn.execute(sql.SQL("CREATE TABLE {}.thing (id integer)").format(sql.Identifier(schema)))
    holder = db.connect(autocommit=False)
    try:
        holder.execute(sql.SQL("LOCK TABLE {}.thing IN ACCESS SHARE MODE").format(sql.Identifier(schema)))
        conn.execute("SET lock_timeout = '100ms'")
        pauses: list[float] = []

        def wait(seconds: float) -> None:
            pauses.append(seconds)
            holder.rollback()

        def step() -> None:
            with conn.transaction():
                conn.execute(sql.SQL("ALTER TABLE {}.thing ADD COLUMN note text").format(sql.Identifier(schema)))

        migrations.locked(step, "the test's migration", pause=wait)

        assert len(pauses) == 1, "the first try gave up on the lock, and the second took it"
        columns = conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = 'thing'",
            (schema,),
        ).fetchall()
        assert ("note",) in columns
    finally:
        holder.close()
        conn.execute("RESET lock_timeout")
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


def test_a_lock_held_through_every_try_stops_the_migrate_and_says_what_to_do(monkeypatch):
    import psycopg

    tries: list[int] = []

    def step() -> None:
        tries.append(1)
        raise psycopg.errors.LockNotAvailable("canceling statement due to lock timeout")

    with pytest.raises(migrations.LockedOut, match="pg_stat_activity"):
        migrations.locked(step, "planner/0092", pause=lambda _: None)
    assert len(tries) == migrations.LOCK_TRIES


@pytest.mark.db
def test_a_migrate_leaves_the_schema_of_a_component_this_release_has_not(conn):
    """Production holds the tables and the migration records of Chatroom, which an earlier release had."""
    assert "chatroom" not in migrations.discover()
    try:
        conn.execute("CREATE SCHEMA chatroom")
        conn.execute("CREATE TABLE chatroom.schema_migrations (version integer PRIMARY KEY, name text NOT NULL)")
        conn.execute("INSERT INTO chatroom.schema_migrations VALUES (1, '0001_chatroom.sql')")
        conn.execute("CREATE TABLE chatroom.entry (id text PRIMARY KEY, owner text NOT NULL)")
        conn.execute("INSERT INTO chatroom.entry VALUES ('e-1', 'ana@example.com')")

        migrations.apply(conn)

        assert migrations.apply(conn) == []
        assert conn.execute("SELECT version FROM chatroom.schema_migrations").fetchall() == [(1,)]
        assert conn.execute("SELECT id FROM chatroom.entry").fetchall() == [("e-1",)]
    finally:
        conn.execute("DROP SCHEMA IF EXISTS chatroom CASCADE")


@pytest.mark.db
def test_a_migrate_leaves_a_table_whose_row_rule_is_in_place_alone(conn):
    """Setting a rule takes a lock every query on its table waits behind, and the migrate runs on every deploy."""
    from meta_harness import row_rules

    migrations.apply(conn)
    table = next(iter(row_rules.RULES))
    conn.execute(f"UPDATE {row_rules.APPLIED} SET applied_at = '2000-01-01' WHERE relation = %s", (table,))

    migrations.apply(conn)

    applied = conn.execute(f"SELECT applied_at FROM {row_rules.APPLIED} WHERE relation = %s", (table,)).fetchone()
    assert applied is not None and applied[0].year == 2000, "an unchanged rule is not set again"
    conn.execute(f"UPDATE {row_rules.APPLIED} SET digest = 'old' WHERE relation = %s", (table,))

    migrations.apply(conn)

    applied = conn.execute(f"SELECT applied_at FROM {row_rules.APPLIED} WHERE relation = %s", (table,)).fetchone()
    assert applied is not None and applied[0].year > 2000, "a changed rule is set again"
