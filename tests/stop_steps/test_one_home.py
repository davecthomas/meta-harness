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


def _picks_a_step(source: str) -> bool:
    """Whether the code reads the table, its conditions or decide's rules, which only the package may."""
    inner = {"table", "conditions", "decide", "facts", "past"}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == "meta_harness.stop_steps":
            if inner & {alias.name for alias in node.names}:
                return True
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.removeprefix("meta_harness.stop_steps.") in inner and "stop_steps" in node.module:
                return True
        elif isinstance(node, ast.Import):
            if any(
                alias.name.startswith(tuple(f"meta_harness.stop_steps.{name}" for name in inner))
                for alias in node.names
            ):
                return True
    return False


def test_no_code_outside_the_package_reads_the_table_itself():
    found = [
        str(path.relative_to(SOURCE))
        for path in SOURCE.rglob("*.py")
        if PACKAGE not in path.parents and _picks_a_step(path.read_text())
    ]
    assert not found, f"{found}: read stop_steps.of, which has every rule before a step"


def test_the_scan_finds_code_that_does():
    assert _picks_a_step("from meta_harness.stop_steps import stops, table")
    assert _picks_a_step("from meta_harness.stop_steps.conditions import state")
    assert _picks_a_step("import meta_harness.stop_steps.decide")
    assert not _picks_a_step("from meta_harness.stop_steps import steps, stops\nfrom meta_harness import stop_steps")


def _reads_what_comes_next(source: str) -> bool:
    """Whether the code can call `stop_steps.of`, whichever way it imports it."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(
            alias.name.startswith("meta_harness.stop_steps") for alias in node.names
        ):
            return True
        names = {alias.name for alias in node.names} if isinstance(node, ast.ImportFrom) else set()
        if isinstance(node, ast.ImportFrom) and (
            (node.module == "meta_harness" and "stop_steps" in names)
            or (node.module == "meta_harness.stop_steps" and "of" in names)
        ):
            return True
    return False


def test_nothing_a_person_sees_reads_what_comes_next_yet():
    # Part 3 of docs/specs/actions-that-fix-the-cause.md has the services read it, and changes this test.
    readers = {
        str(path.relative_to(SOURCE)) for path in SOURCE.rglob("*.py") if _reads_what_comes_next(path.read_text())
    }
    assert readers == {"stop_steps/compare.py", "stop_steps/noted.py"}


def test_the_scan_finds_code_that_reads_what_comes_next():
    assert _reads_what_comes_next("from meta_harness import db, stop_steps")
    assert _reads_what_comes_next("from meta_harness.stop_steps import of")
    assert _reads_what_comes_next("import meta_harness.stop_steps as now")
    assert not _reads_what_comes_next("from meta_harness.stop_steps import noted, stops")


def test_no_module_of_the_package_imports_a_store_when_it_loads():
    code = (
        "import sys\n"
        "from meta_harness.stop_steps import compare, conditions, decide, facts, noted, past, steps, stops, table\n"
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
