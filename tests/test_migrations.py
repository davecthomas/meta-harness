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
def test_a_migrate_drops_what_agent_chat_stored_and_keeps_every_other_rule_of_a_repo(conn):
    """Production holds Agent Chat's schema, the decisions people made in it and the rules those decisions wrote."""
    planner = {migration.name[5:]: migration for migration in migrations.discover()["planner"]}
    dropped = planner["agent_chat_dropped.sql"]
    repo = f"o/r-{uuid.uuid4().hex[:8]}"
    migrations.apply(conn)
    try:
        # The database as the release before left it.
        conn.execute("DELETE FROM planner.schema_migrations WHERE version = %s", (dropped.version,))
        conn.execute(planner["repo_decision.sql"].path.read_text())
        conn.execute("CREATE SCHEMA chatroom")
        conn.execute("CREATE TABLE chatroom.schema_migrations (version integer PRIMARY KEY, name text NOT NULL)")
        conn.execute("INSERT INTO chatroom.schema_migrations VALUES (1, '0001_chatroom.sql')")
        conn.execute("CREATE TABLE chatroom.chat_entry (id text PRIMARY KEY, owner text NOT NULL)")
        conn.execute("INSERT INTO chatroom.chat_entry VALUES ('e-1', 'ana@example.com')")
        conn.execute("INSERT INTO planner.row_rule_applied (relation, digest) VALUES ('chatroom.chat_entry', 'd')")
        conn.execute("INSERT INTO planner.repo_guidance (repo, blob, path) VALUES (%s, 'b1', 'CLAUDE.md')", (repo,))
        for text, status, origin, key in (
            ("Learned.", "kept", "learned", None),
            ("Standard.", "rule", "standard", "k-1"),
            ("Decided.", "proposed", "decision", None),
            # A standard rule a person decided in its own words, and later took out of the file.
            ("Standard, then decided.", "removed", "decision", "k-2"),
        ):
            conn.execute(
                "INSERT INTO planner.repo_rule (repo, text, status, origin, rule_key) VALUES (%s, %s, %s, %s, %s)",
                (repo, text, status, origin, key),
            )
        conn.execute(
            "INSERT INTO planner.repo_decision (id, key, repo, title, stands, why, rule_id, decided_by) "
            "SELECT 'd-' || id, text, repo, 'A title', 'It stands.', 'A reason.', id, 'ana@example.com' "
            "FROM planner.repo_rule WHERE repo = %s AND origin = 'decision'",
            (repo,),
        )

        assert migrations.apply(conn) == [dropped]

        assert migrations.apply(conn) == []
        gone = conn.execute("SELECT to_regnamespace('chatroom'), to_regclass('planner.repo_decision')").fetchone()
        assert gone == (None, None)
        applied = conn.execute("SELECT relation FROM planner.row_rule_applied WHERE relation ~ '^chatroom'")
        assert applied.fetchall() == [], "nor the record of a row rule its tables had"
        guidance = conn.execute("SELECT * FROM planner.repo_guidance WHERE repo = %s", (repo,))
        assert guidance.description and "path" not in [column.name for column in guidance.description]
        assert len(guidance.fetchall()) == 1, "what a run read of the repo's file stays"
        rules = conn.execute(
            "SELECT text, status, origin, rule_key FROM planner.repo_rule WHERE repo = %s ORDER BY id", (repo,)
        ).fetchall()
        assert rules == [
            ("Learned.", "kept", "learned", None),
            ("Standard.", "rule", "standard", "k-1"),
            ("Standard, then decided.", "removed", "standard", "k-2"),
        ], "a standard rule keeps its key, so no repo is offered it twice"
    finally:
        # Whatever failed above, every other test reads the tables as `mh migrate` leaves them.
        conn.execute("DROP SCHEMA IF EXISTS chatroom CASCADE")
        conn.execute("DELETE FROM planner.row_rule_applied WHERE relation ~ '^chatroom'")
        migrations.apply(conn)
        for table in ("repo_rule", "repo_guidance"):
            conn.execute(sql.SQL("DELETE FROM planner.{} WHERE repo = %s").format(sql.Identifier(table)), (repo,))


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
