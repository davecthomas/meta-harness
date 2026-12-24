"""Each table has one owner, and only the owner's files name it in their SQL.

The owner is the package of src/meta_harness/ that the table's schema is named after, or the code OWNER_EXCEPTIONS
names. Other code calls a function of the owner's, or joins the owner's piece: a constant that selects one table's
columns by name. A migration may name any table.
"""

import ast
import re
from collections.abc import Iterator, Mapping
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path
from typing import NamedTuple

import pytest

from source_strings import texts

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"

# The tables that the package their schema is named after does not own, with the package or the top-level module that
# writes them. A new table belongs to its schema's package and needs no entry.
OWNER_EXCEPTIONS = {
    "planner.health_*": "health",
    "planner.model_spend": "spend.py",
    "planner.own_issue": "trackers",
    "planner.pass_due": "passes.py",
    "planner.row_rule_applied": "row_rules.py",
    "planner.tracker_account": "trackers",
    "tasks.security_review": "run_service",
    "tasks.stop": "stop_steps",
}

# The coherence scan of the design-and-scope skill reports an entry added to any list here, and a count that rose. It
# knows a list by its name, so each name holds EXCEPT or ALLOWED, or is NOT_MOVED.

# The access checks, with how many times each names a table it does not own: owners.py gives each store the condition
# for who may see a goal, and row_rules.py sets the same rule on the tables themselves.
ALLOWED = {
    "owners.py": 8,
    "row_rules.py": 49,
}
# The files that keep a table's name alone, outside a query, with how many.
ALLOWED_NAMES = {
    # Its watch describes each announced field by its table.
    "events/announced.py": 4,
}
# Each piece an owner lends to joins, with a file that uses it. A new one is a join across owners: write a function of
# the owner's instead when one can answer.
ALLOWED_PIECES = {
    ("costs/store.py:DAILY_COSTS_TO_JOIN", "planner/sysadmin.py"),
    ("planner/store.py:GOALS_TO_JOIN", "events/announced.py"),
    ("planner/store.py:GOALS_TO_JOIN", "health/store.py"),
    ("planner/store.py:GOALS_TO_JOIN", "health/verifying.py"),
    ("planner/store.py:LINKS_TO_JOIN", "health/verifying.py"),
    ("stop_steps/stops.py:STOPS_TO_JOIN", "events/announced.py"),
    ("supervisor/standing.py:STANDINGS_TO_JOIN", "planner/stuck_causes.py"),
    ("tasks/approvals.py:APPROVALS_TO_JOIN", "planner/change_authors.py"),
    ("tasks/store.py:TASKS_TO_JOIN", "events/announced.py"),
    ("tasks/store.py:TASKS_TO_JOIN", "events/store.py"),
    ("tasks/store.py:TASKS_TO_JOIN", "health/verifying.py"),
    ("tasks/store.py:TASKS_TO_JOIN", "planner/change_authors.py"),
    ("tasks/store.py:TASKS_TO_JOIN", "planner/check_limits.py"),
    ("tasks/store.py:TASKS_TO_JOIN", "planner/goal_edits.py"),
    ("tasks/store.py:TASKS_TO_JOIN", "planner/own_edits.py"),
    ("tasks/store.py:TASKS_TO_JOIN", "planner/recent_repos.py"),
    ("tasks/store.py:TASKS_TO_JOIN", "planner/stuck_causes.py"),
    ("tasks/store.py:TASKS_TO_JOIN", "planner/sysadmin.py"),
    ("tasks/store.py:TASKS_TO_JOIN", "planner/trust.py"),
}
# The files still to move, with how many times each names another owner's table. This list only shrinks.
NOT_MOVED = {
    "run_service/base_checks.py": 2,
    "run_service/checks_again.py": 2,
    "run_service/document_fix.py": 1,
    "run_service/merge_credit.py": 3,
    "run_service/repo_holder.py": 2,
    "run_service/run_folders.py": 2,
    "run_service/security_review.py": 2,
    "stop_steps/facts.py": 2,
    "stop_steps/stops.py": 15,
    "supervisor/loop.py": 3,
    "tasks/store.py": 5,
}
# The files that pull requests open when this test was written add names to, with the most each may hold. Once one
# merges, the next change here moves its files to NOT_MOVED, or their statements to the owner.
ALLOWED_ARRIVING = {
    # PR #2040, the stop check.
    "planner/refresh.py": 1,
    "planner/sweep.py": 1,
    # PR #2048, the chatroom. Its seven tables join the ones row_rules.py holds the rule for.
    "chatroom/service.py": 1,
    "row_rules.py": 56,
    # PR #2049, the chatroom's agents.
    "chatroom/jobs.py": 1,
    "chatroom/notes.py": 2,
    "chatroom/voices.py": 2,
}

_CREATED = re.compile(r'CREATE\s+(?:UNLOGGED\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w."]+)', re.IGNORECASE)
# One table's columns by name, each under its own name or an older one: no condition, order, limit or parameter.
_PIECE = re.compile(r"SELECT (?!DISTINCT )\w+(?: AS \w+)?(?:, \w+(?: AS \w+)?)* FROM \w+\.\w+")


class Named(NamedTuple):
    """A table another owner holds, named in one of a file's strings."""

    line: int
    table: str
    text: str


@cache
def _tables() -> frozenset[str]:
    """Every table a migration makes, by its full name, one that a later migration dropped too."""
    found = set()
    for path in SRC.glob("*/migrations/*.sql"):
        for name in _CREATED.findall(path.read_text(encoding="utf-8")):
            name = name.replace('"', "")
            found.add(name if "." in name else f"{path.parent.parent.name}.{name}")
    return frozenset(found)


@cache
def _table_name() -> re.Pattern[str]:
    return re.compile(rf"(?<![\w.])({'|'.join(sorted(map(re.escape, _tables())))})(?!\w)")


@cache
def _sources() -> dict[str, str]:
    """Each Python file's source, by its path under src/meta_harness."""
    return {path.relative_to(SRC).as_posix(): path.read_text(encoding="utf-8") for path in sorted(SRC.rglob("*.py"))}


def _owner(table: str) -> str:
    exceptions = (owner for name, owner in OWNER_EXCEPTIONS.items() if fnmatchcase(table, name))
    return next(exceptions, table.split(".")[0])


def _holder(file: str) -> str:
    """The package a file is in, or the file itself for a module at the top."""
    return file.split("/")[0]


def _identified(tree: ast.AST) -> Iterator[tuple[int, str]]:
    """Each table that sql.Identifier names with its schema and its name written out."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == "Identifier":
            parts = [each.value for each in node.args[:2] if isinstance(each, ast.Constant)]
            if len(parts) == 2:
                yield node.lineno, ".".join(map(str, parts))


def _others(source: str, file: str) -> list[Named]:
    """Each table of another owner that the file's strings name, once for each string that names it."""
    tree = ast.parse(source)
    return sorted(
        Named(line, table, text)
        for line, text in [*texts(tree), *_identified(tree)]
        for table in set(_table_name().findall(text))
        if _owner(table) != _holder(file)
    )


def _off(found: Mapping[str, int], listed: Mapping[str, int], arriving: Mapping[str, int]) -> list[str]:
    """Each file that names more tables of other owners than the lists give it, or fewer."""
    wrong = []
    for file in sorted({*found, *listed, *arriving}):
        count, least = found.get(file, 0), listed.get(file, 0)
        most = arriving.get(file, least)
        if not least <= count <= most:
            wrong.append(f"{file} holds {count}, and the lists give it {least if count < least else most}")
    return wrong


def _constants(source: str, file: str) -> dict[str, str]:
    """The SQL each constant at the top of a module holds, by file:NAME, when it names a table of the file's owner."""
    found = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        else:
            continue
        text = " ".join(text for _, text in texts(node.value)) if node.value is not None else ""
        if isinstance(target, ast.Name) and any(_owner(t) == _holder(file) for t in _table_name().findall(text)):
            found[f"{file}:{target.id}"] = text
    return found


def _borrowed(source: str, file: str, constants: Mapping[str, str]) -> set[str]:
    """The SQL constants of other owners that the file takes, by file:NAME."""
    tree = ast.parse(source)
    bound = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            bound.update({each.asname or each.name: f"{node.module}.{each.name}" for each in node.names})
        elif isinstance(node, ast.Import):
            bound.update({each.asname: each.name for each in node.names if each.asname})
    used = set(bound.values())
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            first, _, rest = ast.unparse(node).partition(".")
            used.add(f"{bound.get(first, first)}.{rest}")
    dotted = {f"meta_harness.{name.replace('/', '.').replace('.py:', '.')}": name for name in constants}
    return {dotted[name] for name in used & dotted.keys() if _holder(dotted[name]) != _holder(file)}


def _muxxy_imports(source: str) -> list[str]:
    """Each import of Muxxy's own code, one inside a function too."""
    return [
        ast.unparse(node)
        for node in ast.walk(ast.parse(source))
        if (isinstance(node, ast.Import) and any(each.name.split(".")[0] == "meta_harness" for each in node.names))
        or (isinstance(node, ast.ImportFrom) and (node.level or (node.module or "").split(".")[0] == "meta_harness"))
    ]


def test_only_a_tables_owner_names_it():
    named = {file: _others(source, file) for file, source in _sources().items()}
    lists = (ALLOWED, ALLOWED_NAMES, NOT_MOVED)
    listed = {file: count for each in lists for file, count in each.items()}
    assert len(listed) == sum(map(len, lists)), "a file stands in one of ALLOWED, ALLOWED_NAMES and NOT_MOVED"

    wrong = _off({file: len(found) for file, found in named.items() if found}, listed, ALLOWED_ARRIVING)

    lines = [
        f"  {file}:{each.line} names {each.table}, which {_owner(each.table)} owns"
        for file in named
        if any(said.startswith(f"{file} ") for said in wrong)
        for each in named[file]
    ]
    assert not wrong, (
        "Call a function of the owner's for another owner's table, and lower a file's count once its statements have "
        "moved:\n" + "\n".join([*wrong, *lines])
    )


def test_a_file_that_keeps_table_names_queries_none_of_them():
    queries = [
        f"{file}:{each.line}"
        for file in ALLOWED_NAMES
        for each in _others(_sources()[file], file)
        if each.text != each.table
    ]
    assert not queries, f"move each query to the table's owner, as in every other file: {queries}"


def test_each_piece_is_one_tables_columns_and_the_list_names_who_joins_it():
    constants = {name: text for file, source in _sources().items() for name, text in _constants(source, file).items()}
    used = {(name, file) for file, source in _sources().items() for name in _borrowed(source, file, constants)}

    assert used - ALLOWED_PIECES == set(), "call a function of the owner's in place of its SQL"
    assert ALLOWED_PIECES - used == set(), "take out what no file joins any more"
    built = sorted(name for name, _ in used if not _PIECE.fullmatch(constants[name]))
    assert not built, f"a piece selects one table's columns by name and nothing else: {built}"


def test_every_table_has_an_owner_that_exists():
    assert {"config.active", "planner.health_auto_start", "tasks.task"} <= _tables(), (
        "a name with no schema is its package's, and a dropped table is still a name"
    )
    unknown = [name for name in OWNER_EXCEPTIONS if not any(fnmatchcase(table, name) for table in _tables())]
    assert not unknown, f"no migration makes these tables of OWNER_EXCEPTIONS: {unknown}"
    nobodys = {table: _owner(table) for table in _tables() if not (SRC / _owner(table)).exists()}
    assert not nobodys, f"no such package or module owns these: {nobodys}"


def test_a_rows_module_imports_no_muxxy_code():
    # So any module can import it, whatever that module's package imports.
    rows = {file: _muxxy_imports(source) for file, source in _sources().items() if file.endswith("/rows.py")}
    assert rows and not {file: found for file, found in rows.items() if found}, rows


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ('conn.execute("SELECT status FROM tasks.task WHERE id = %s", (task_id,))', ["tasks.task"]),
        ('conn.execute("UPDATE tasks.task SET status = %s", (status,))', ["tasks.task"]),
        (
            'conn.execute("SELECT 1 FROM planner.goal g " "JOIN tasks.task t ON t.goal_id = g.id "\n'
            '"JOIN tasks.task_message m ON m.task_id = t.id JOIN tasks.task o ON o.goal_id = g.id")',
            ["tasks.task", "tasks.task_message"],
        ),
        ('conn.execute(f"SELECT {COLUMNS} FROM tasks.task {where} LIMIT 1")', ["tasks.task"]),
        ('conn.execute("SELECT 1 FROM " + "tasks" + ".task WHERE id = " + mark)', ["tasks.task"]),
        ("""conn.execute(f"SELECT {', '.join(['tasks.task.id'])} FROM {table}")""", ["tasks.task"]),
        ('TASK = "tasks.task"\nconn.execute(f"SELECT 1 FROM {TASK}")', ["tasks.task"]),
        ('sql.SQL("SELECT 1 FROM {}").format(sql.Identifier("tasks", "task"))', ["tasks.task"]),
        # The exceptions: tasks.stop is not the task service's, and planner.health_problem is not the planner's.
        ('conn.execute("SELECT 1 FROM tasks.stop, planner.health_problem")', ["planner.health_problem", "tasks.stop"]),
        # The planner's own, a longer name, a module's path and what a docstring says.
        ('conn.execute("SELECT 1 FROM planner.goal JOIN planner.issue_link ON true")', []),
        ('log.info("meta_harness.tasks.task and tasks.tasks")', []),
        ('def status():\n    """Reads tasks.task."""\n    # And tasks.stop.', []),
        ('sql.Identifier("planner", "goal"), sql.Identifier(schema, "task"), sql.Identifier("tasks")', []),
    ],
)
def test_the_look_finds_each_way_to_name_another_owners_table(source, found):
    assert [each.table for each in _others(source, "planner/goals.py")] == found


def test_the_look_knows_an_owner_that_is_a_module_or_was_given_the_table():
    source = 'conn.execute("SELECT 1 FROM planner.model_spend, planner.health_problem")'
    assert [each.table for each in _others(source, "spend.py")] == ["planner.health_problem"]
    assert [each.table for each in _others(source, "health/store.py")] == ["planner.model_spend"]
    assert len(_others(source, "planner/spend.py")) == 2


def test_a_count_above_or_below_the_lists_fails_and_one_arriving_may_be_as_high_as_its_own():
    listed, arriving = {"a.py": 2, "b.py": 3}, {"b.py": 5, "new.py": 1}
    assert _off({"a.py": 2, "b.py": 3}, listed, arriving) == []
    assert _off({"a.py": 2, "b.py": 5, "new.py": 1}, listed, arriving) == []
    assert _off({"a.py": 3, "b.py": 6, "new.py": 2, "other.py": 1}, listed, arriving) == [
        "a.py holds 3, and the lists give it 2",
        "b.py holds 6, and the lists give it 5",
        "new.py holds 2, and the lists give it 1",
        "other.py holds 1, and the lists give it 0",
    ]
    assert _off({"a.py": 1, "b.py": 2}, listed, arriving) == [
        "a.py holds 1, and the lists give it 2",
        "b.py holds 2, and the lists give it 3",
    ]


@pytest.mark.parametrize(
    "source",
    [
        "from meta_harness.tasks import store\nf'JOIN ({store.TASKS}) t'",
        "from meta_harness.tasks import store as task_store\nf'JOIN ({task_store.TASKS}) t'",
        "def read():\n    from meta_harness.tasks.store import TASKS as PIECE\n    f'JOIN ({PIECE}) t'",
        "import meta_harness.tasks.store\nf'JOIN ({meta_harness.tasks.store.TASKS}) t'",
        "import meta_harness.tasks.store as task_store\nf'JOIN ({task_store.TASKS}) t'",
    ],
)
def test_the_look_finds_another_owners_sql_however_it_is_imported(source):
    held = _constants('TASKS: LiteralString = "SELECT id FROM tasks.task"\nNAMES = ("id", "status")', "tasks/store.py")
    assert held == {"tasks/store.py:TASKS": "SELECT id FROM tasks.task"}
    assert _borrowed(source, "planner/goals.py", held) == {"tasks/store.py:TASKS"}
    assert _borrowed(source, "tasks/service.py", held) == set(), "the owner's own"


@pytest.mark.parametrize(
    ("piece", "good"),
    [
        ("SELECT id, status FROM tasks.task", True),
        ("SELECT id, state AS status FROM tasks.task", True),
        ("SELECT * FROM tasks.task", False),
        ("SELECT DISTINCT goal_id FROM tasks.task", False),
        ("SELECT id FROM tasks.task WHERE goal_id IS NOT NULL", False),
        ("SELECT id FROM tasks.task ORDER BY id", False),
        ("SELECT t.id FROM tasks.task t JOIN tasks.stop s ON s.task_id = t.id", False),
    ],
)
def test_a_piece_is_one_tables_columns_by_name(piece, good):
    assert bool(_PIECE.fullmatch(piece)) is good


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("import psycopg\nfrom psycopg.rows import dict_row", []),
        ("from meta_harness import db", ["from meta_harness import db"]),
        ("import meta_harness.db", ["import meta_harness.db"]),
        ("def read():\n    from . import store", ["from . import store"]),
    ],
)
def test_the_look_finds_muxxy_code_that_a_module_imports(source, found):
    assert _muxxy_imports(source) == found
