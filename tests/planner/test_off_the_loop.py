"""The planner's async code does its database work off the event loop.

An `async def` runs on the one loop that serves every request and every pass of the planner. A connection
opened there, or a function called there that opens one, holds the whole service up for as long as the
database takes: a goal's save that waited on its label's lock once stalled every page. So an `async def` runs
its database work with `asyncio.to_thread`, as `set_watch` and every caller of `change_with` do."""

import ast
from pathlib import Path

PLANNER = Path(__file__).resolve().parents[2] / "src" / "meta_harness" / "planner"
# What service.py gives a route module to read a goal with: it opens a connection.
GIVEN = {"load"}
# Files whose async code still opens a connection on the loop. The list only shrinks.
NOT_MOVED = {
    "base_fix.py",
    "github_api.py",
    "health_api.py",
    "intake.py",
    "lessons.py",
    "plan_api.py",
    "plan_review.py",
    "ready_api.py",
    "unstick_api.py",
    "user_keys_api.py",
    "yolo.py",
}


def _direct_calls(node: ast.AST) -> list[ast.Call]:
    """The calls in the node's own body, and not those in a function or lambda it defines: those run when called,
    which for a function handed to asyncio.to_thread is off the loop."""
    found: list[ast.Call] = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(child, ast.Call):
            found.append(child)
        found.extend(_direct_calls(child))
    return found


def _opens(call: ast.Call) -> bool:
    """Whether the call opens a connection: a pool's, or one of db's."""
    func = call.func
    if not isinstance(func, ast.Attribute):
        return False
    owner = func.value.attr if isinstance(func.value, ast.Attribute) else getattr(func.value, "id", "")
    return (owner == "pool" and func.attr == "connection") or (owner == "db" and func.attr in {"session", "connect"})


def _name(call: ast.Call) -> str:
    return call.func.id if isinstance(call.func, ast.Name) else ""


def _blocking(tree: ast.Module) -> set[str]:
    """The names of the file's plain functions that open a connection, themselves or through another of them."""
    defs = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
    found = set(GIVEN)
    while True:
        more = {d.name for d in defs if any(_opens(c) or _name(c) in found for c in _direct_calls(d))}
        if more <= found:
            return found
        found |= more


def on_the_loop(source: str) -> list[str]:
    """Each call in the source's async code that opens a connection on the loop, as its line and function."""
    tree = ast.parse(source)
    blocking = _blocking(tree)
    return [
        f"line {call.lineno} in {node.name}"
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
        for call in _direct_calls(node)
        if _opens(call) or _name(call) in blocking
    ]


def test_no_async_code_in_the_planner_opens_a_connection_on_the_loop():
    found = {path.name: on_the_loop(path.read_text(encoding="utf-8")) for path in sorted(PLANNER.glob("*.py"))}
    added = {name: calls for name, calls in found.items() if calls and name not in NOT_MOVED}
    assert not added, f"run the database work with asyncio.to_thread: {added}"
    assert not sorted(name for name in NOT_MOVED if not found.get(name)), "take what has moved out of NOT_MOVED"


def test_the_look_finds_a_connection_opened_on_the_loop_directly_or_through_a_helper():
    source = """
async def route(goal_id):
    with app.state.pool.connection() as conn:
        store.get(conn, goal_id)
    with db.session(autocommit=True) as conn:
        pass
    reads(goal_id)
    load(goal_id)

def reads(goal_id):
    return helper(goal_id)

def helper(goal_id):
    with pool.connection() as conn:
        return conn
"""
    assert on_the_loop(source) == ["line 3 in route", "line 5 in route", "line 7 in route", "line 8 in route"]


def test_the_look_passes_database_work_run_in_a_thread():
    source = """
async def route(goal_id):
    def save():
        with app.state.pool.connection() as conn:
            store.get(conn, goal_id)

    await asyncio.to_thread(save)
    await asyncio.to_thread(load, goal_id)
    await asyncio.to_thread(lambda: change(goal_id))
    pure(goal_id)

def change(goal_id):
    with db.session() as conn:
        return conn

def pure(goal_id):
    return goal_id
"""
    assert on_the_loop(source) == []
