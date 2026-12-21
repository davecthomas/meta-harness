"""A goal's open and running statuses are said once, beside GOAL_STATUSES in store.py, and every list of goals that
has not ended reads them there: a status added to a goal is added to them once, not to a copy in each file."""

import ast
import re
from pathlib import Path

import pytest

from meta_harness.planner import store

pytestmark = pytest.mark.console_source

ROOT = Path(__file__).resolve().parents[2]
PLANNER = ROOT / "src" / "meta_harness" / "planner"
# A set of statuses that is not the open or running set on purpose, by its module, with why.
EXCEPTIONS = {
    "running_time.py": "the statuses a goal counts running time in when no move says so: it reviews, plans or runs",
    "service.py": "planning_goals: the goals that can have a plan in the making, so not one in its review yet",
}


def test_an_open_goal_has_not_ended_and_a_running_one_is_open_and_not_paused():
    assert set(store.OPEN_GOAL_STATUSES) == store.GOAL_STATUSES - {"met", "canceled"}
    assert set(store.RUNNING_GOAL_STATUSES) == set(store.OPEN_GOAL_STATUSES) - {"paused"}


def test_the_console_lists_the_open_statuses_the_planner_does():
    text = (ROOT / "console" / "src" / "api.ts").read_text()
    declared = re.search(r"export const OPEN_GOAL_STATUSES = \[([^\]]*)\];", text)
    assert declared, "console/src/api.ts declares OPEN_GOAL_STATUSES"
    assert set(re.findall(r'"(\w+)"', declared.group(1))) == set(store.OPEN_GOAL_STATUSES)
    # The Goals page's Open filter and the goals a new goal may wait for read that one constant: no other file
    # writes out its own.
    copies = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "console" / "src").rglob("*.ts*")
        if path.name != "api.ts"
        and ".test." not in path.name
        and re.search(r'\[\s*"(planning|reviewing)",\s*"(planning|active)",', path.read_text())
    ]
    assert copies == []


def _status_tuples(tree: ast.AST) -> list[int]:
    """The lines of a tuple, list or set of three or more goal statuses, planning and active among them, written out
    in the module."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and len(node.elts) >= 3:
            values = {elt.value for elt in node.elts if isinstance(elt, ast.Constant)}
            if len(values) == len(node.elts) and {"planning", "active"} <= values <= store.GOAL_STATUSES:
                found.append(node.lineno)
    return found


def test_no_planner_module_but_store_writes_out_a_set_of_open_statuses():
    found = {
        path.name: lines
        for path in sorted(PLANNER.glob("*.py"))
        if path.name != "store.py" and (lines := _status_tuples(ast.parse(path.read_text())))
    }
    assert set(found) == set(EXCEPTIONS), (
        f"{found} write out statuses: read store.OPEN_GOAL_STATUSES or store.RUNNING_GOAL_STATUSES, or say in "
        "EXCEPTIONS why the set differs"
    )


def test_no_planner_query_writes_out_the_statuses_it_reads():
    found = [
        path.name
        for path in sorted(PLANNER.glob("*.py"))
        if re.search(r"status\s+IN\s*\(\s*'(reviewing|planning|active)'", path.read_text(), re.IGNORECASE)
    ]
    assert found == [], f"{found} write statuses into a query: pass store's set as a parameter (status = ANY(%s))"


def test_a_goal_that_ended_puts_its_canceled_task_in_canceled_and_its_failed_one_in_stopped():
    from meta_harness.planner import board

    def row(ref: str, status: str) -> dict:
        return {
            "ref": ref, "title": "x", "state": "open", "depends_on": [], "task_id": ref, "task_status": status,
            "split_into": [], "replaced": False,
        }  # fmt: skip

    rows = [row("a", "canceled"), row("b", "failed")]
    tasks = [{"id": r["ref"], "status": r["task_status"], "standing": {"owner": "workflow"}} for r in rows]
    placed = board.place({"id": "g-1", "status": "canceled"}, rows, tasks, [])
    assert [r["column"] for r in placed] == ["canceled", "stopped"]
