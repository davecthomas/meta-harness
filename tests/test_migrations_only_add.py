"""A migration only adds (docs/specs/deploys-disrupt-no-work.md). A deploy runs the old code beside the new schema
while the services restart, so a migration never drops or renames what code still names, never changes a column's
type and never makes a column required. A table or column is dropped in a later pull request, once no code names it.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = sorted((ROOT / "src" / "meta_harness").glob("*/migrations/*.sql"))
CODE = [
    *(p for p in (ROOT / "src" / "meta_harness").rglob("*.py")),
    *(ROOT / "console" / "src").rglob("*.ts"),
    *(ROOT / "console" / "src").rglob("*.tsx"),
]

NAME = r'"?([a-z_][a-z0-9_]*)"?'
QUALIFIED = rf"(?:{NAME}\.)?{NAME}"
DROPS = re.compile(rf"\bDROP\s+(?:TABLE|VIEW|SCHEMA|MATERIALIZED\s+VIEW)\s+(?:IF\s+EXISTS\s+)?{QUALIFIED}", re.I)
DROP_COLUMN = re.compile(rf"\bDROP\s+(?:COLUMN\s+)?(?:IF\s+EXISTS\s+)?{NAME}\s*(?:CASCADE|RESTRICT)?\s*$", re.I)
NEVER = {
    "renames a table or a column": re.compile(
        r"\bRENAME\s+(?:TO|COLUMN)\b|\bALTER\s+TABLE\s+\S+\s+RENAME\s+\w+\s+TO\b", re.I
    ),
    "changes a column's type": re.compile(r"\bALTER\s+(?:COLUMN\s+)?\S+\s+(?:SET\s+DATA\s+)?TYPE\b", re.I),
    "makes a column required": re.compile(r"\bSET\s+NOT\s+NULL\b", re.I),
}
# A column, never a constraint: ADD CONSTRAINT ... CHECK (x IS NOT NULL) adds no column.
ADDS_REQUIRED = re.compile(
    r"\bADD\s+(?!CONSTRAINT\b)(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?\S+[^,;]*\bNOT\s+NULL\b", re.I
)


def _statements(text: str) -> list[str]:
    without = re.sub(r"--[^\n]*", "", text)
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
        for clause in re.split(r",(?![^()]*\))", statement):
            clause = clause.strip()
            if ADDS_REQUIRED.search(clause) and not re.search(r"\bDEFAULT\b", clause, re.I):
                found.append(f"adds a required column with no default: {clause}")
            if re.match(r"(?:ALTER\s+TABLE\s+\S+(?:\s+\S+)?\s+)?DROP\s+COLUMN\b", clause, re.I):
                column = DROP_COLUMN.search(clause)
                if column and _named(column.group(1), code):
                    found.append(f"drops the column {column.group(1)}, which code still names")
        for match in DROPS.finditer(statement):
            if _named(match.group(2), code):
                found.append(f"drops {match.group(2)}, which code still names")
    return found


def test_no_migration_drops_renames_or_requires_what_old_code_reads():
    code = "\n".join(path.read_text() for path in CODE if "migrations" not in path.parts)
    found = {path.relative_to(ROOT).as_posix(): removals(path.read_text(), code) for path in MIGRATIONS}

    assert not {path: why for path, why in found.items() if why}


def test_the_scan_finds_each_kind_of_removal():
    code = "goal.status and planner.plan are read; plan_note is read"
    assert removals("ALTER TABLE goal RENAME COLUMN status TO state;", code)
    assert removals("ALTER TABLE goal RENAME TO goals;", code)
    assert removals("ALTER TABLE goal ALTER COLUMN status TYPE integer USING 0;", code)
    assert removals("ALTER TABLE goal ALTER COLUMN status SET NOT NULL;", code)
    assert removals("ALTER TABLE goal ADD COLUMN owner text NOT NULL;", code)
    assert removals("ALTER TABLE goal DROP COLUMN IF EXISTS status;", code)
    assert removals("DROP TABLE IF EXISTS planner.plan;", code)
    assert removals("ALTER TABLE goal ADD COLUMN a text, DROP COLUMN plan_note;", code)


def test_the_scan_lets_a_migration_add_and_drop_what_no_code_names():
    code = "goal.status is read"
    assert not removals("ALTER TABLE goal ADD COLUMN IF NOT EXISTS note text;", code)
    assert not removals("ALTER TABLE goal ADD COLUMN tries integer NOT NULL DEFAULT 0;", code)
    assert not removals(
        "CREATE TABLE IF NOT EXISTS t (id text PRIMARY KEY, at timestamptz NOT NULL DEFAULT now());", code
    )
    assert not removals("ALTER TABLE goal DROP COLUMN IF EXISTS forgotten;", code)
    assert not removals("ALTER TABLE goal ADD CONSTRAINT has_plan CHECK (plan IS NOT NULL) NOT VALID;", code)
    assert not removals("DROP INDEX IF EXISTS goal_status_idx; ALTER TABLE goal DROP CONSTRAINT goal_check;", code)
