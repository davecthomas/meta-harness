"""No plan, no start (docs/technical-design.md, "Creating a goal"): one function makes a goal, the store alone moves a goal to
active, and one function turns a goal's issue into a task. The code tests fail code that does any of them
another way; the database tests show each refusal."""

import ast
import pathlib
import uuid

import goal_rows
import psycopg
import pytest

from meta_harness import db, migrations
from meta_harness.planner import store

SRC = pathlib.Path(__file__).resolve().parents[2] / "src" / "meta_harness"
STORE_MODULE = "meta_harness.planner.store"
# The one maker of goals, and the only function that makes a task for a goal's issue. A planning or review task
# is the planner's own run over the goal, which makes the plan: planning.py makes a planning task, and
# review_run.py the review task of each subject plan_review.py and others give it.
MAKES_GOALS = {"planner/goals.py"}
MAKES_ISSUE_TASKS = {("planner/sweep.py", "new_task")}
MAKES_PLANNER_RUNS = {"planner/planning.py", "planner/plan_review.py", "planner/review_run.py"}


def _files() -> list[tuple[str, ast.Module]]:
    return [(str(path.relative_to(SRC)), ast.parse(path.read_text())) for path in sorted(SRC.rglob("*.py"))]


def _store_names(tree: ast.Module) -> set[str]:
    """The names a module gives the planner's store when it imports it."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "meta_harness.planner":
            names |= {alias.asname or alias.name for alias in node.names if alias.name == "store"}
        if isinstance(node, ast.Import):
            names |= {alias.asname for alias in node.names if alias.name == STORE_MODULE and alias.asname}
    return names


def _enclosing(tree: ast.Module) -> dict[ast.AST, str]:
    """The name of the function each node sits in."""
    found: dict[ast.AST, str] = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                found.setdefault(node, fn.name)
    return found


def test_only_the_goal_maker_creates_a_goal() -> None:
    callers = []
    for name, tree in _files():
        stores = _store_names(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "create"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in stores
            ):
                callers.append(name)
    assert set(callers) == MAKES_GOALS, f"make a goal with planner/goals.make, not store.create: {callers}"


def test_only_new_task_makes_a_task_for_a_goals_issue() -> None:
    makers = []
    for name, tree in _files():
        inside = _enclosing(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            made = node.func
            if isinstance(made, ast.Attribute) and made.attr == "to_thread" and node.args:
                made = node.args[0]
            if not (isinstance(made, ast.Attribute) and made.attr == "create"):
                continue
            if {"goal_id", "external_ref"} <= {kw.arg for kw in node.keywords if kw.arg} or (
                name == "planner/sweep.py" and inside.get(node) == "new_task"
            ):
                makers.append((name, inside.get(node, "")))
    others = {(name, fn) for name, fn in makers if name not in MAKES_PLANNER_RUNS}
    assert others == MAKES_ISSUE_TASKS, f"make a goal's task with sweep.new_task: {sorted(others)}"


def test_only_the_store_writes_a_goals_status() -> None:
    writers = []
    for name, tree in _files():
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = " ".join(node.value.split())
                if "UPDATE planner.goal SET" in text and "status =" in text.split("WHERE")[0]:
                    writers.append(name)
    assert set(writers) <= {"planner/store.py"}, f"move a goal with store.update: {writers}"


@pytest.mark.db
def test_the_store_refuses_to_make_a_goal_with_no_approved_plan_active(conn, real_plans) -> None:
    goal = store.create(conn, "ana", store.NewGoal(statement="Work.", repos=["o/r"], label=f"mh:{uuid.uuid4().hex}"))
    assert goal["status"] == "planning" and store.started(goal) == "planning"
    with pytest.raises(store.NoPlan, match="no approved plan"):
        store.update(conn, goal["id"], status="active")
    conn.execute("UPDATE planner.goal SET plan_approved_at = now() WHERE id = %s", (goal["id"],))
    moved, _ = store.update(conn, goal["id"], status="active")
    assert moved["status"] == "active" and moved["started_at"]


@pytest.mark.db
def test_the_database_refuses_an_active_goal_with_no_approved_plan(conn) -> None:
    goal_id = goal_rows.insert(conn, "ana", status="planning")
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE planner.goal SET status = 'active' WHERE id = %s", (goal_id,))


@pytest.mark.db
def test_an_issue_its_goals_plan_never_decided_on_is_not_covered(conn, real_plans) -> None:
    goal_id = goal_rows.insert(conn, "ana")
    ref = f"github:o/r#{uuid.uuid4().int % 10**9}"
    store.save_link(conn, ref, goal_id, "o/r", "open", [], None)
    assert not store.plan_covers(conn, goal_id, ref)
    conn.execute("UPDATE planner.issue_link SET planned_at = now() WHERE ref = %s", (ref,))
    assert store.plan_covers(conn, goal_id, ref)


@pytest.mark.db
def test_a_left_out_issue_and_the_parts_of_an_unplanned_one_are_not_covered(conn, real_plans) -> None:
    """A plan's decision to leave an issue out covers no run of it, nor does adding it back, and an issue split
    before any plan decided on it runs no part (the reviews of PR #1180)."""
    goal_id = goal_rows.insert(conn, "ana")
    left, whole, part = (f"github:o/r#{uuid.uuid4().int % 10**9}" for _ in range(3))
    for ref in (left, whole, part):
        store.save_link(conn, ref, goal_id, "o/r", "open", [], None)
    conn.execute("UPDATE planner.issue_link SET dropped = true, planned_at = now() WHERE ref = %s", (left,))
    assert not store.plan_covers(conn, goal_id, left)
    store.add_refs(conn, goal_id, [(left, "o/r")])
    assert not store.plan_covers(conn, goal_id, left)

    conn.execute("UPDATE planner.issue_link SET split_into = %s WHERE ref = %s", ([part], whole))
    assert not store.plan_covers(conn, goal_id, part)
    conn.execute("UPDATE planner.issue_link SET planned_at = now() WHERE ref = %s", (whole,))
    assert store.plan_covers(conn, goal_id, part)


@pytest.fixture
def conn():
    """The planner's database, migrated; the test skips without Postgres, as the code tests above never do."""
    try:
        with db.connect() as migrating:
            migrations.apply(migrating)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")
    with db.connect(autocommit=True) as conn:
        yield conn
