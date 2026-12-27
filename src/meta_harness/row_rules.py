"""Which rows of the users' tables a piece of work may read, held by the database (AGENTS.md).

A console user reads the goals the access table lets their role read, and everything made for them: a goal's
tasks, plans, runs, costs and the rest (owners.py says which goals, access_levels.py holds the table). A sysadmin
also reads every other user's goal while their work reads widely (`muxxy.reading`: a read about one goal or task,
or of the list of every goal). Each connection says who is asking, in which role and whether it reads widely
(db.session), and works as the role `muxxy_app`, to which the row rules below apply, so a query that names no owner
is held to them all the same. Work that names nobody, such as a service's own loop, reads every row, as before.

The rules hold reads only. A person may read goals they may not change, so a write is checked where it is made: its
store's change load asks `owners.may_change` (or `may_approve` for an approval). A rule on writes would refuse an
insert that reads back a row the writer may not read, such as an event about no goal. Postgres still holds an upsert
(`ON CONFLICT DO UPDATE`) and a write that returns its row (`RETURNING`) to the read rule. So a write of a row its
writer may not read, such as a cost of no goal, opens its session as `Work.for_deployment`. Postgres holds an update
or delete that names its rows (`WHERE`) to the read rule too, so a change, which never only reads, finds no row of
another user's goal, a sysadmin's included.

`planner.goal` holds the rule itself. A table that names a goal shows the rows of the goals its reader may see,
and one that names only a task shows the rows of the tasks they may see: the rule is said once. A table whose rows
belong to one person, by its `owner`, shows each person only their own, an admin included; its writer returns
the row it writes, so a person writes only their own too. Events are read
only through their store, which holds them to `owners.event_clause`, and have no rule here: an event about no goal
is written in users' requests, and a rule would refuse its insert.

`apply` runs at the end of every `mh migrate`, as the tables' owner, and makes the role, its grants, and the rules
again. Each step can run any number of times.
"""

from __future__ import annotations

import hashlib
from typing import LiteralString, cast

import psycopg
from psycopg import sql

from meta_harness import access_levels, db, migrations, owners

GOAL = "planner.goal"
TASK = "tasks.task"
# The tables whose rows belong to a goal, by their goal_id. A row of no goal is shown to every reader, as before.
BY_GOAL = (
    "planner.base_fix",
    "planner.document_fix",
    "planner.document_review",
    "planner.filing",
    "planner.goal_embedding",
    "planner.goal_next_steps",
    "planner.goal_spec",
    "planner.goal_update",
    "planner.health_problem",
    "planner.issue_link",
    "planner.issue_moved",
    "planner.plan",
    "planner.plan_left_out",
    "planner.plan_review",
    "planner.plan_suggestion",
    "planner.repo_rule",
    "planner.started_item",
    "planner.yolo_step",
    "run_service.base_repair",
    "supervisor.remedy",
)
# The tables of what a goal spent or may spend, by their goal_id: a goal's rows go to those who see its spend, which
# stays its owner's for a Muxxy dev reading a goal the devs share (access_levels.sees_spend). A row of no goal is
# shown to every reader, as before.
SPEND_BY_GOAL = ("costs.daily_cost", "costs.hourly_cost", "planner.model_spend", "run_service.goal_grant")
# The tables whose rows belong to a task, by their task_id.
BY_TASK = (
    "planner.ended_pull_request",
    "planner.pull_request_end",
    "run_service.base_check",
    "run_service.guidance_writer",
    "run_service.routing_decision",
    "run_service.run",
    "scheduler.repo_area_lock",
    "scheduler.sandbox_slot",
    "scheduler.task_hold",
    "supervisor.standing",
    "tasks.approval",
    "tasks.pushed",
    "tasks.security_review",
    "tasks.stop",
    "tasks.task_message",
    "tasks.workflow_change",
)
# The tables whose rows belong to one person, by their owner: no other reads them, an admin included.
# Knowing a task, even as its operator, gives no access to its owner's room.
BY_OWNER = (
    "chatroom.chat_draft",
    "chatroom.chat_entry",
    "chatroom.chat_note",
    "chatroom.chat_pair",
    "chatroom.chat_room",
    "chatroom.chat_run",
    "chatroom.chat_seat",
    "chatroom.chat_turn",
    "planner.talk_line",
    "planner.user_notice",
)
# The tables a Muxxy dev's trust is decided from (planner/trust.py, planner/muxxy_devs.py): a sysadmin's and the
# services' alone. A dev who read them would know their score. The secret the spot checks are drawn with is nobody's
# but the services'.
BY_SYSADMIN = ("planner.trust_record", "planner.muxxy_change", "planner.issue_authors")
BY_SERVICE = ("planner.trust_secret",)
# Read only through their store, which applies the owner's rule itself.
BY_STORE = ("events.event",)

READER = "planner.muxxy_user()"
ADMIN = "planner.muxxy_admin()"
# The reader's role (access_levels.ROLES). A connection from code before the role names none, and reads as an admin
# or a user by its admin flag.
ROLE = "planner.muxxy_role()"
OWN_REPO = "planner.muxxy_own_repo()"
# Whether the reader's work reads widely (db.READING), which an area of access_levels.WHILE_READING needs.
READING = "planner.muxxy_reading()"
FUNCTIONS = f"""
CREATE OR REPLACE FUNCTION {READER} RETURNS text LANGUAGE sql STABLE AS
$$ SELECT COALESCE(current_setting('{db.ASKING[0]}', true), '') $$;
CREATE OR REPLACE FUNCTION {ADMIN} RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT COALESCE(current_setting('{db.ASKING[1]}', true), '') = '1' $$;
CREATE OR REPLACE FUNCTION {READING} RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT COALESCE(current_setting('{db.READING}', true), '') = '1' $$;
CREATE OR REPLACE FUNCTION {ROLE} RETURNS text LANGUAGE sql STABLE AS
$$ SELECT COALESCE(NULLIF(current_setting('{db.ASKING[2]}', true), ''),
   CASE WHEN {ADMIN} THEN '{access_levels.ADMIN}' ELSE '{access_levels.USER}' END) $$;
CREATE OR REPLACE FUNCTION {OWN_REPO} RETURNS text LANGUAGE sql STABLE AS
$$ SELECT COALESCE(current_setting('{db.ASKING[3]}', true), '') $$;
CREATE OR REPLACE FUNCTION {owners.ON_MUXXY_REPO}(text[]) RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT {OWN_REPO} <> '' AND EXISTS (SELECT 1 FROM unnest($1) AS repo WHERE lower(repo) = {OWN_REPO}) $$;
CREATE OR REPLACE FUNCTION {owners.TEAMMATE}(text) RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT EXISTS (SELECT 1 FROM planner.console_user u WHERE lower(u.email) = lower($1)
   AND u.status <> 'deprovisioned' AND (u.role = 'admin' OR u.muxxy_dev)) $$;
"""
EVERYTHING = f"{READER} = ''"


def _readers(area: str, spend: bool = False) -> str:
    """The roles that read a goal area, as a SQL condition on the reader's role, and for an area that holds only
    while the work reads widely (access_levels.WHILE_READING), that it does. spend: only the roles that see its spend
    too (access_levels.sees_spend)."""
    roles = [role for role in access_levels.readers(area) if not spend or access_levels.sees_spend(role, area)]
    found = f"{ROLE} IN ({', '.join(repr(role) for role in roles)})" if roles else "false"
    return f"{found} AND {READING}" if area in access_levels.WHILE_READING else found


def _goals(spend: bool = False) -> str:
    """owners.may_read as a condition on planner.goal's own columns: a goal's owner, and each other area of the goals'
    access table to the roles it lets read it. spend: only the goals whose spend those readers see too."""
    return " OR ".join(
        [
            EVERYTHING,
            owners.OWN_SQL.format(user=READER),
            *(f"({owners.AREA_SQL[area]} AND {_readers(area, spend)})" for area in owners.AREA_SQL),
        ]
    )


RULES: dict[str, str] = {
    GOAL: _goals(),
    # owners.goal_clause: a task of no goal is an admin's, as the deployment's own.
    TASK: f"{EVERYTHING} OR goal_id IN (SELECT id FROM {GOAL}) OR (goal_id IS NULL AND {ADMIN})",
    **{table: f"{EVERYTHING} OR goal_id IS NULL OR goal_id IN (SELECT id FROM {GOAL})" for table in BY_GOAL},
    # owners.shows_spend: of the goals a reader reads, those whose spend they see.
    **{
        table: f"{EVERYTHING} OR goal_id IS NULL OR goal_id IN (SELECT id FROM {GOAL} WHERE {_goals(spend=True)})"
        for table in SPEND_BY_GOAL
    },
    **{table: f"{EVERYTHING} OR task_id IS NULL OR task_id IN (SELECT id FROM {TASK})" for table in BY_TASK},
    **{table: f"{EVERYTHING} OR lower(owner) = {READER}" for table in BY_OWNER},
    **{table: f"{EVERYTHING} OR {ADMIN}" for table in BY_SYSADMIN},
    **{table: EVERYTHING for table in BY_SERVICE},
}


# The policies each users' table gets, the first one holding its rule: muxxy_reads reads by the rule, and the role
# may insert, update and delete what it reads.
POLICIES: tuple[tuple[str, str], ...] = (
    ("muxxy_reads", "CREATE POLICY {} ON {} FOR SELECT USING ({})"),
    ("muxxy_inserts", "CREATE POLICY {} ON {} FOR INSERT WITH CHECK (true)"),
    ("muxxy_updates", "CREATE POLICY {} ON {} FOR UPDATE USING (true) WITH CHECK (true)"),
    ("muxxy_deletes", "CREATE POLICY {} ON {} FOR DELETE USING (true)"),
)
# Where apply keeps the rule each table has in place (planner migration 0092).
APPLIED = "planner.row_rule_applied"


def _digest(rule: str) -> str:
    """What a table's rule is, with the policies that carry it: a change to either applies it again."""
    return hashlib.sha256("\n".join([rule, *(text for _, text in POLICIES)]).encode()).hexdigest()


def _in_place(conn: psycopg.Connection, table: str) -> bool:
    """Whether the table has row level security on, with each of its policies."""
    schema, name = table.split(".")
    row = conn.execute(
        "SELECT c.relrowsecurity AND (SELECT count(*) FROM pg_policies p WHERE p.schemaname = %s "
        "AND p.tablename = %s AND p.policyname = ANY(%s)) = %s "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relname = %s",
        (schema, name, [policy for policy, _ in POLICIES], len(POLICIES), schema, name),
    ).fetchone()
    return bool(row and row[0])


def _set(conn: psycopg.Connection, table: str, rule: str, digest: str) -> None:
    """Puts the table's rule in place, and records it, in one transaction."""
    with conn.transaction():
        target = _name(table)
        conn.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(target))
        # The rules are this module's own text, never a caller's.
        reads = sql.SQL(cast(LiteralString, rule))
        for policy, text in POLICIES:
            name = sql.Identifier(policy)
            conn.execute(sql.SQL("DROP POLICY IF EXISTS {} ON {}").format(name, target))
            conn.execute(sql.SQL(cast(LiteralString, text)).format(name, target, reads))
        conn.execute(
            f"INSERT INTO {APPLIED} (relation, digest) VALUES (%s, %s) "
            "ON CONFLICT (relation) DO UPDATE SET digest = EXCLUDED.digest, applied_at = now()",
            (table, digest),
        )


def _name(table: str) -> sql.Composable:
    schema, name = table.split(".")
    return sql.Identifier(schema, name)


def apply(conn: psycopg.Connection, schemas: list[str]) -> None:
    """Makes the role every connection works as, grants it each schema's tables, and sets each users' table's
    rule. conn: the tables' owner's, in autocommit. A table whose rule is in place as written is left alone: a
    deploy runs this beside the services, and setting a rule takes a lock every query on the table waits behind."""
    role = sql.Identifier(db.APP_ROLE)
    conn.execute(
        sql.SQL(
            "DO $$ BEGIN CREATE ROLE {} NOLOGIN; EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$"
        ).format(role)
    )
    # A superuser may work as any role; an owner that is not one needs to be a member.
    member = conn.execute("SELECT pg_has_role(current_user, %s, 'MEMBER')", (db.APP_ROLE,)).fetchone()
    if not (member and member[0]):
        conn.execute(sql.SQL("GRANT {} TO CURRENT_USER").format(role))
    for schema in schemas:
        name = sql.Identifier(schema)
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(name, role))
        conn.execute(sql.SQL("GRANT ALL ON ALL TABLES IN SCHEMA {} TO {}").format(name, role))
        conn.execute(sql.SQL("GRANT ALL ON ALL SEQUENCES IN SCHEMA {} TO {}").format(name, role))
        conn.execute(sql.SQL("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA {} TO {}").format(name, role))
    conn.execute(FUNCTIONS)
    conn.execute(sql.SQL("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA planner TO {}").format(role))
    # Only the tables' owner keeps what is in place: the role may not mark a rule applied.
    conn.execute(sql.SQL("REVOKE ALL ON {} FROM {}").format(_name(APPLIED), role))
    applied = dict(conn.execute(f"SELECT relation, digest FROM {APPLIED}").fetchall())
    for table, rule in RULES.items():
        digest = _digest(rule)
        if applied.get(table) == digest and _in_place(conn, table):
            continue
        migrations.locked(
            lambda table=table, rule=rule, digest=digest: _set(conn, table, rule, digest), f"the row rule of {table}"
        )
