"""A migration only adds (docs/technical-design.md, "Deploys"). A deploy runs the old code beside the new schema
while the services restart, so a migration never drops or renames what code still names, never changes a column's
type and never makes a column required or refuses a write old code makes. A table or column is dropped in a later
pull request, once no code names it.
"""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.console_source

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = sorted((ROOT / "src" / "meta_harness").glob("*/migrations/*.sql"))
CODE = [
    *(p for p in (ROOT / "src" / "meta_harness").rglob("*.py")),
    *(ROOT / "console" / "src").rglob("*.ts"),
    *(ROOT / "console" / "src").rglob("*.tsx"),
]
# Migrations that refuse a write old code makes, on purpose, each with why.
ALLOWED = {
    "src/meta_harness/planner/migrations/0066_user_key_typesafe.sql": (
        "it widens the check it replaces by one provider, so every write old code makes passes it"
    ),
    "src/meta_harness/planner/migrations/0089_goal_active_has_plan.sql": (
        "it refuses what old code did wrong: starting a goal whose plan nobody approved (no-plan-no-start.md)"
    ),
    "src/meta_harness/planner/migrations/0114_health_dead_columns.sql": (
        "it drops health_problem.draft, which no code reads since the check replaced the draft: the word draft "
        "the scan finds is a plan's draft or a draft pull request"
    ),
    "src/meta_harness/planner/migrations/0124_goal_plan_only_dropped.sql": (
        "it drops planner.goal.plan_only, which no code reads or writes since 1.93.2: the plan_only the scan finds is "
        "a field of a new goal's request (tests/test_compat.py LEGACY)"
    ),
    "src/meta_harness/planner/migrations/0142_agent_chat_dropped.sql": (
        "it drops what Agent Chat stored, which no code reads or writes since the release that removed it: the chatroom "
        "the scan finds is the name its past spend is counted under, and the path is a file's or a URL's in other code"
    ),
}

NAME = r'"?([a-z_][a-z0-9_]*)"?'
# What follows DROP in an ALTER TABLE that drops no column.
NOT_A_COLUMN = r"(?:not|default|constraint|identity|expression|index|trigger|policy|owned)\b"
DROP_COLUMN = re.compile(rf"\bdrop\s+(?!{NOT_A_COLUMN})(?:column\s+)?(?:if\s+exists\s+)?{NAME}")
DROP_RELATION = re.compile(r"\bdrop\s+(?:table|view|schema|materialized\s+view)\s+(?:if\s+exists\s+)?(.+)$")
NEVER = {
    "renames a table or a column": re.compile(
        r"\brename\s+to\b|\brename\s+(?:column\s+)?(?!constraint\b|to\b)\S+\s+to\b"
    ),
    "changes a column's type": re.compile(r"\balter\s+(?:column\s+)?\S+\s+(?:set\s+data\s+)?type\b"),
    "makes a column required": re.compile(r"\bset\s+not\s+null\b"),
    "takes a column's default away": re.compile(r"\balter\s+(?:column\s+)?\S+\s+drop\s+default\b"),
    "adds a check old code's writes may fail": re.compile(r"\badd\s+(?:constraint\s+\S+\s+)?check\b"),
}
# A column, never a constraint.
ADDS_REQUIRED = re.compile(r"\badd\s+(?!constraint\b)(?:column\s+)?(?:if\s+not\s+exists\s+)?\S+[^,;]*\bnot\s+null\b")


def _statements(text: str) -> list[str]:
    """Each statement, lowercased as Postgres reads an unquoted name, comments out. A DO block's statements are
    read one by one."""
    without = re.sub(r"--[^\n]*", "", text).lower()
    return [" ".join(s.split()) for s in without.split(";") if s.strip()]


def _named(name: str, code: str) -> bool:
    return re.search(rf"\b{re.escape(name)}\b", code) is not None


def removals(text: str, code: str) -> list[str]:
    """What the migration TEXT does that old code running beside it could fail on, given all the CODE there is."""
    found = []
    for statement in _statements(text):
        for why, pattern in NEVER.items():
            if pattern.search(statement):
                found.append(f"{why}: {statement}")
        if "alter table" in statement:
            for clause in re.split(r",(?![^()]*\))", statement):
                if ADDS_REQUIRED.search(clause) and "default" not in clause:
                    found.append(f"adds a required column with no default: {clause.strip()}")
                for column in DROP_COLUMN.findall(clause):
                    if _named(column, code):
                        found.append(f"drops the column {column}, which code still names")
        for listed in DROP_RELATION.findall(statement):
            for relation in re.sub(r"\s+(?:cascade|restrict)$", "", listed).split(","):
                name = relation.strip().strip('"').split(".")[-1].strip('"')
                if _named(name, code):
                    found.append(f"drops {name}, which code still names")
    return found


def test_no_migration_drops_renames_or_requires_what_old_code_reads():
    code = "\n".join(path.read_text() for path in CODE if "migrations" not in path.parts)
    found = {path.relative_to(ROOT).as_posix(): removals(path.read_text(), code) for path in MIGRATIONS}

    assert not {path: why for path, why in found.items() if why and path not in ALLOWED}
    assert all(found[path] for path in ALLOWED), "a migration ALLOWED names breaks nothing now: take it off"


def test_the_scan_finds_each_kind_of_removal():
    code = "goal.status and planner.plan are read; plan_note is read"
    for text in (
        "ALTER TABLE goal RENAME COLUMN status TO state;",
        "ALTER TABLE goal RENAME TO goals;",
        "ALTER TABLE IF EXISTS goal RENAME status TO state;",
        "ALTER TABLE ONLY goal RENAME status TO state;",
        "ALTER TABLE goal ALTER COLUMN status TYPE integer USING 0;",
        "ALTER TABLE goal ALTER COLUMN status SET NOT NULL;",
        "ALTER TABLE goal ALTER COLUMN status DROP DEFAULT;",
        "ALTER TABLE goal ADD COLUMN owner text NOT NULL;",
        "ALTER TABLE goal ADD CONSTRAINT has_plan CHECK (plan IS NOT NULL) NOT VALID;",
        "ALTER TABLE goal DROP COLUMN IF EXISTS status;",
        "ALTER TABLE goal DROP status;",
        "ALTER TABLE IF EXISTS planner.goal DROP COLUMN Status;",
        "ALTER TABLE goal ADD COLUMN a text, DROP COLUMN plan_note;",
        "DROP TABLE IF EXISTS planner.plan;",
        "DROP TABLE IF EXISTS planner.other, planner.plan CASCADE;",
        "DO $$ BEGIN ALTER TABLE goal DROP COLUMN status; END $$;",
    ):
        assert removals(text, code), text


def test_the_scan_lets_a_migration_add_and_drop_what_no_code_names():
    code = "goal.status is read"
    for text in (
        "ALTER TABLE goal ADD COLUMN IF NOT EXISTS note text;",
        "ALTER TABLE goal ADD COLUMN tries integer NOT NULL DEFAULT 0;",
        "CREATE TABLE IF NOT EXISTS t (id text PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), CHECK (id <> ''));",
        "ALTER TABLE goal DROP COLUMN IF EXISTS forgotten;",
        "ALTER TABLE goal ALTER COLUMN status DROP NOT NULL;",
        "DROP INDEX IF EXISTS goal_status_idx; ALTER TABLE goal DROP CONSTRAINT goal_check;",
        "ALTER TABLE goal RENAME CONSTRAINT goal_check TO goal_status_check;",
    ):
        assert not removals(text, code), text
