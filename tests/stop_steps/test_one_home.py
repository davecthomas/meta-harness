"""Every way a run can end has a row in the table of a stopped task's steps, and the package stays one home that the
workflow sandbox can load."""

import ast
import subprocess
import sys
from pathlib import Path

import meta_harness
from meta_harness import outside
from meta_harness.stop_steps import conditions, steps, table
from meta_harness.supervisor import failures

SOURCE = Path(meta_harness.__file__).parent
PACKAGE = SOURCE / "stop_steps"


def _unruled(names: set[str]) -> set[str]:
    return {name for name in names if name not in table.ROWS}


def test_every_cause_permission_and_diagnosis_has_a_row():
    assert not _unruled(set(failures.CAUSES)), "add a row to stop_steps/table.py ROWS"
    assert not _unruled(set(failures.PERMISSIONS)) and not _unruled({name for name, _ in failures.DIAGNOSES})


def test_the_check_of_the_rows_finds_a_cause_with_none():
    assert _unruled({"max_turns", "a_new_cause"}) == {"a_new_cause"}
    assert table.row("a_new_cause", False) is table.ROWS[table.UNKNOWN], "until it has one it is unknown"


def test_every_outside_system_reads_as_an_outage():
    assert outside.BY_ID and {table.row(system, False).condition for system in outside.BY_ID} == {
        conditions.SYSTEM_DOWN
    }


def test_each_row_names_known_steps_and_a_known_condition():
    rows = [*table.ROWS.values(), table.MUXXY_FAILED]
    named = {offer.step for row in rows for offer in row.offers} | {step for row in rows for step in row.own}
    named |= {row.over for row in rows} - {"", table.TO_REVIEW}
    assert named <= set(steps.STEPS) and {row.condition for row in rows} <= set(conditions.CONDITIONS)
    listed = {step for condition in conditions.CONDITIONS.values() for step in condition.steps}
    assert listed <= set(steps.STEPS)


def _reached(source: str, package: str) -> set[str]:
    """The full name of everything the code imports, and of what it then reads from an imported name with a dot.
    package: the one the code is in, which a relative import starts from."""
    # Two functions may give one name to two things, so each name has all of them.
    bound: dict[str, set[str]] = {}
    found: set[str] = set()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name if alias.asname else alias.name.split(".")[0]
                bound.setdefault(alias.asname or name, set()).add(name)
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            above = package.split(".")[: len(package.split(".")) - node.level + 1] if node.level else []
            for alias in node.names:
                name = ".".join([*above, *filter(None, [node.module]), alias.name])
                bound.setdefault(alias.asname or alias.name, set()).add(name)
                found.add(name)
    for node in ast.walk(tree):
        path: list[str] = []
        while isinstance(node, ast.Attribute):
            path.insert(0, node.attr)
            node = node.value
        if path and isinstance(node, ast.Name) and node.id in bound:
            found |= {".".join([name, *path]) for name in bound[node.id]}
    return found


def _package(path: Path) -> str:
    return ".".join(("meta_harness", *path.relative_to(SOURCE).parent.parts))


# What only the package reads: the table, its conditions, decide's rules, and the facts now and then.
_INNER = {"table", "conditions", "decide", "facts", "past"}


def _picks_a_step(source: str, package: str = "meta_harness.tasks") -> bool:
    reached = [name.split(".") for name in _reached(source, package)]
    return any(name[:2] == ["meta_harness", "stop_steps"] and _INNER.intersection(name[2:]) for name in reached)


def test_no_code_outside_the_package_reads_the_table_itself():
    found = [
        str(path.relative_to(SOURCE))
        for path in SOURCE.rglob("*.py")
        if PACKAGE not in path.parents and _picks_a_step(path.read_text(), _package(path))
    ]
    assert not found, f"{found}: read stop_steps.of, which has every rule before a step"


def test_the_scan_finds_code_that_does():
    assert _picks_a_step("from meta_harness.stop_steps import stops, table")
    assert _picks_a_step("from meta_harness.stop_steps.conditions import state")
    assert _picks_a_step("import meta_harness.stop_steps.decide")
    assert _picks_a_step("from ..stop_steps.table import ROWS")
    assert _picks_a_step("from .stop_steps import table", "meta_harness")
    assert _picks_a_step("from meta_harness.stop_steps import stops\nstops.table.ROWS")
    assert _picks_a_step("from meta_harness import stop_steps as now\nnow.stops.table.ROWS")
    twice = "def a():\n    from meta_harness.stop_steps import stops as x\n    x.table.ROWS\n"
    assert _picks_a_step(twice + "def b():\n    from meta_harness import errors as x\n    x.YoursToFix\n")
    assert not _picks_a_step("from meta_harness.stop_steps import steps, stops\nfrom meta_harness import stop_steps")
    assert not _picks_a_step("from meta_harness.stop_steps import stops\nstops.standing([])\nplan.table.rows")


def _reads_what_comes_next(source: str, package: str = "meta_harness.tasks") -> bool:
    """Whether the code can call `stop_steps.of` or `offers`, whichever way it reaches the package or the function."""
    ways = {"meta_harness.stop_steps", "meta_harness.stop_steps.of", "meta_harness.stop_steps.offers"}
    return bool(ways & _reached(source, package)) or "import meta_harness.stop_steps" in source


def test_nothing_a_person_sees_reads_what_comes_next_yet():
    # waiting.py saves the steps for the Task Manager, which tells the pages of a change and acts on none. Part 4 of
    # docs/specs/actions-that-fix-the-cause.md has the services read it, and changes this test.
    readers = {
        str(path.relative_to(SOURCE))
        for path in SOURCE.rglob("*.py")
        if _reads_what_comes_next(path.read_text(), _package(path))
    }
    assert readers == {"stop_steps/compare.py", "stop_steps/waiting.py"}


def test_the_scan_finds_code_that_reads_what_comes_next():
    assert _reads_what_comes_next("from meta_harness import db, stop_steps")
    assert _reads_what_comes_next("from meta_harness.stop_steps import of")
    assert _reads_what_comes_next("from meta_harness.stop_steps import offers")
    assert _reads_what_comes_next("import meta_harness.stop_steps as now")
    assert _reads_what_comes_next("from ..stop_steps import of")
    assert _reads_what_comes_next("from .. import stop_steps")
    assert not _reads_what_comes_next("from meta_harness.stop_steps import noted, stops")


def test_no_module_of_the_package_imports_a_store_when_it_loads():
    code = (
        "import sys\n"
        "from meta_harness.stop_steps import compare, conditions, decide, facts, noted, past, steps, stops, table, waiting\n"
        "print([name for name in sys.modules if name.startswith('meta_harness') and name.endswith(('.store', '.loop'))])"
    )
    loaded = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60)
    assert loaded.stdout.strip() == "[]"


def test_the_failures_never_import_the_table():
    # The workflow sandbox loads failures.py, and stop_steps reads it.
    names = {
        name
        for node in ast.walk(ast.parse(Path(failures.__file__).read_text()))
        if isinstance(node, ast.Import | ast.ImportFrom)
        for name in (getattr(node, "module", None) or "", *(alias.name for alias in node.names))
    }
    assert "meta_harness" in names and not [name for name in names if "stop_steps" in name]
